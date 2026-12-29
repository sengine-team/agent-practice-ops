"""Units of a parallel run, plan approval, drift checks, and consult rulings.

``units.json`` lives in ``<git common dir>/agent-ops/<run_id>/units.json``;
owner approvals and ``units done`` proofs live under ``runs/<run_id>/`` in the
Agent Ops state folder.
"""

from __future__ import annotations

import hashlib
import json
import os
import time
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import (
    modules,
    run_policy,
    units_codec,
    units_diff,
)
from agent_ops import units_lifecycle as _lc
from agent_ops import units_store as _st
from agent_ops.plan_source import parse_plan as parse_plan
from agent_ops.plan_source import parse_plan_full as parse_plan_full
from agent_ops.runs import atomic_write, file_lock, log_event
from agent_ops.state_reads import read_json_object_strict
from agent_ops.tiers import is_read_only_mode
from agent_ops.unit_rows import UNIT_ID as UNIT_ID
from agent_ops.unit_rows import UNIT_ID_RULE as UNIT_ID_RULE
from agent_ops.units_codec import (
    Approval,
    Units,
    approve_phrase,
    done_units,
    file_sha,
)
from agent_ops.units_diff import diff_units
from agent_ops.units_lifecycle import (
    BlockRequest,
    ConsultRuling,
    block_unit,
    satisfied_deps,
)
from agent_ops.units_store import (
    done_path,
    git_toplevel,
    load_approval,
    load_done,
    load_object,
    load_units,
    units_dir,
    units_path,
)

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping, Sequence

    from agent_ops import ledger
    from agent_ops.unit_rows import Unit as Unit
    from agent_ops.unit_rows import UnitStatus as UnitStatus
    from agent_ops.units_lifecycle import ConsultVerdict as ConsultVerdict

approval_path, main_checkout, store_dir = (
    _st.approval_path,
    _st.main_checkout,
    _st.store_dir,
)
claimable, plan_changed, restore_units = (
    _lc.claimable,
    units_diff.plan_changed,
    _lc.restore_units,
)
set_status, skeleton_open, unblock = _lc.set_status, _lc.skeleton_open, _lc.unblock


@dataclass(frozen=True)
class _ApprovalRequest:
    """The fixed facts required to record one plan authorization."""

    repo: Path
    run_id: str
    prompt_text: str
    now: float
    expected: Units | None = None
    require_missing: bool = False
    recovery: bool = False
    previous_sha: str | None = None


@dataclass(frozen=True)
class PlanState:
    """What the hook read for a run with units.

    ``held`` says why edits and commits are held; it is empty when the plan
    is approved and ``units.json`` matches the approved copy.
    """

    held: str
    units: Units | None
    approval: Approval | None
    done: frozenset[str] = frozenset()  # units with a passing ``units done``
    confirmable: bool = False

    def finite_work_finished(
        self, merged: Collection[str], *, external: Collection[str] = ()
    ) -> bool:
        """Whether every approved unit in a finite plan has finished."""
        if self.held or self.units is None or self.approval is None:
            return False
        policy = self.units.run_policy
        if policy and (policy.backlog_paths or policy.backlog_cmd):
            return False
        checked = done_units(self.units, self.done)
        finished = satisfied_deps(self.units, merged, checked)
        return bool(self.units.units) and all(
            row.id in finished and (row.id in checked or row.id in external)
            for row in self.units.units
        )


class InitRefused(ValueError):
    """``units init`` would throw away a run's progress or move its units."""


class ApprovalUnusable(ValueError):
    """The run has an approval file that cannot be read as an approval."""


# Ledger kinds that mean the run had an approval, whatever is at its path now.
APPROVED, LOST = "plan-approved", "approval-lost"


def approval_recorded(repo: Path, run_id: str) -> bool:
    """Whether the run was ever approved, by anything that outlives the file."""
    from agent_ops import ledger

    folder = units_dir(repo, run_id)
    try:
        entries = [] if folder is None else ledger.read(folder)
    except (OSError, UnicodeError):
        return True  # it may hold the record
    return (
        _st.approval_exists(run_id)
        or any(entry.kind in (APPROVED, LOST) for entry in entries)
        or _approval_logged(run_id)
    )


def _approval_logged(run_id: str) -> bool:
    """The event log's record, which is all that older approvals left."""
    try:
        with _st.events_file().open(encoding="utf-8", errors="replace") as log:
            return any(_may_record_approval(line, run_id) for line in log)
    except FileNotFoundError:
        return False
    except OSError:
        return True  # it may hold the record, so only the owner may approve


def _may_record_approval(line: str, run_id: str) -> bool:
    """Whether this event line is, or may have been cut short from, the record."""
    from agent_ops.jsontypes import loads_object

    if run_id not in line:
        return False
    if (row := loads_object(line)) is None:
        return True
    return row.get("kind") == APPROVED and row.get("run") == run_id


def _check_logs(repo: Path, run_id: str) -> None:
    """Refuse, before any write, a ledger or event log that cannot be added to."""
    from agent_ops import ledger

    folder = units_dir(repo, run_id)
    logs = [_st.events_file()]
    if folder is not None:
        logs.append(ledger.ledger_path(folder))
    for log in logs:
        try:
            log.open("r+b").close()
        except OSError as exc:
            missing = isinstance(exc, FileNotFoundError)
            if missing and (not log.is_symlink() or log.resolve().parent.is_dir()):
                continue  # the first line makes the file
            raise ValueError(
                f"Cannot read and write {log}: {exc.strerror}. Nothing was "
                "changed. Repair it, then run units init again."
            ) from exc


def run_started(repo: Path, run_id: str) -> bool:
    """Whether anything shows the run is past its first ``units init``."""
    from agent_ops import ledger

    if approval_recorded(repo, run_id) or os.path.lexists(done_path(run_id)):
        return True
    folder = units_dir(repo, run_id)
    # Damaged, unreadable or emptied, these still show the run got this far.
    if folder is not None and any(
        map(os.path.lexists, (folder / "claims", ledger.ledger_path(folder)))
    ):
        return True
    path = units_path(repo, run_id)
    current = _st.units_at(path)
    if current is None:  # a file that cannot be read may show a start
        return path is not None and os.path.lexists(path)
    return any(u.status != "todo" for u in current.units)


def _note_lost_approval(repo: Path, run_id: str) -> None:
    """Record that there was an approval, in case its damaged file is removed."""
    from agent_ops import ledger

    folder = units_dir(repo, run_id)
    if folder is not None:
        ledger.append_durable(folder, LOST, time.time())


def _accept_repeat(repo: Path, units: Units, *, first: bool) -> None:
    """Refuse a repeat of an approved plan, unless it finishes an ``init`` that
    stopped before the run record was updated."""
    previous = _st.units_at(units_path(repo, units.run))
    if first and previous is not None and previous.plan_sha == units.plan_sha:
        return
    run_id = units.run
    raise InitRefused(
        f"Run {run_id}: the plan is approved and unchanged, so units init "
        "would only reset its progress. To repair units.json, run "
        "`agent-ops units restore`."
    )


def _secure_approval_evidence(repo: Path, run_id: str) -> None:
    """Before units init changes a run with no usable approval, keep the proof of it."""
    if _st.approval_exists(run_id):
        _note_lost_approval(repo, run_id)
        raise ApprovalUnusable(
            f"Run {run_id}: {approval_path(run_id)} is there but cannot be used "
            "as an approval, so units init changed nothing. Put back a good copy "
            "of that file, or end this run and start a new one."
        )
    if run_started(repo, run_id):
        _note_lost_approval(repo, run_id)  # a changed plan resets the other proof


def init_units(
    plan_file: Path,
    run_id: str,
    *,
    units_repo: str | None = None,
    now: float | None = None,
) -> tuple[Path, Units]:
    """Write ``units.json`` from a plan; returns the repo and the units.

    ``units_repo`` is the run's units repo, if it has one: units never move
    to another repo. While an approval exists and the plan is unchanged,
    init is refused, since it could only reset progress. On a changed plan
    each unit whose check is the one approved keeps its status and its
    ``units done`` record; the rest start again at ``todo``. Nothing counts
    until the owner approves the new plan.

    Raises InitRefused for those refusals, and ValueError when the plan is
    outside git, its table is malformed or it names unknown modules.
    """
    repo, plan = prepare_units(plan_file, run_id, units_repo=units_repo)
    install_units(repo, plan, now=now, first=units_repo is None)
    return repo, plan


def prepare_units(
    plan_file: Path, run_id: str, *, units_repo: str | None = None
) -> tuple[Path, Units]:
    """Read and validate the plan without publishing any run state."""
    try:
        raw = plan_file.read_bytes()
    except OSError as exc:
        raise ValueError(f"Cannot read {plan_file}: {exc.strerror}") from exc
    found, integrator, integrator_config_writes, policy = parse_plan_full(
        raw.decode(errors="replace")
    )
    repo = git_toplevel(plan_file.parent)
    if repo is None:
        raise ValueError(f"{plan_file} is not in a git repo")
    repo = repo.resolve()
    if units_repo is not None and Path(units_repo).resolve() != repo:
        raise InitRefused(
            f"Run {run_id} already has its units in {units_repo}; units init "
            f"never moves them to {repo}."
        )
    _check_modules(repo, found)
    sha = hashlib.sha256(raw).hexdigest()
    units = Units(
        run=run_id,
        plan=plan_file.resolve().relative_to(repo).as_posix(),
        plan_sha=sha,
        integrator_paths=integrator,
        units=found,
        run_policy=policy,
        integrator_config_writes=integrator_config_writes,
    )
    return repo, units


def install_units(
    repo: Path, units: Units, *, now: float | None = None, first: bool = True
) -> None:
    """Install the validated plan for a declared run, preserving approved progress."""
    run_id = units.run
    approval = load_approval(run_id)
    if approval is not None and approval.plan_sha == units.plan_sha:
        _accept_repeat(repo, units, first=first)
        return
    path = units_path(repo, run_id)
    if path is None:
        raise ValueError(f"{repo} is not a git repo")
    _check_logs(repo, run_id)
    if approval is None:
        _secure_approval_evidence(repo, run_id)
    with file_lock(path):
        previous = _st.units_at(path)
        if (
            approval is None
            and previous is not None
            and previous.plan_sha == units.plan_sha
            and approval_recorded(repo, run_id)
        ):
            return  # the approval was removed; keep the progress for `approve`
        kept = _keep_progress(units, previous, approval)
        atomic_write(path, units_codec.units_json(units))
    _keep_done(run_id, kept)
    stamp = now if now is not None else time.time()
    if first and previous is None and approval is None:
        _ = record_initial_approval(repo, run_id, units, stamp)
    elif approval is not None:
        _try_run_policy_approval(repo, run_id, approval, units, stamp)


def _auth_key(unit: Unit) -> tuple[object, ...]:
    """Authorization-relevant fields whose change invalidates prior progress."""
    return (
        tuple(unit.check),
        tuple(unit.modules),
        tuple(unit.config_writes),
        unit.machine,
        unit.mode,
        unit.irreversibility,
    )


def _keep_progress(
    units: Units, previous: Units | None, approval: Approval | None
) -> frozenset[str]:
    """Keep prior status/done only when authorization-relevant fields match."""
    if approval is None or previous is None:
        return frozenset()
    approved_keys = {unit.id: _auth_key(unit) for unit in approval.units.units}
    statuses: dict[str, UnitStatus] = {u.id: u.status for u in previous.units}
    kept: set[str] = set()
    for unit in units.units:
        status = statuses.get(unit.id)
        if status is not None and approved_keys.get(unit.id) == _auth_key(unit):
            unit.status = status
            kept.add(unit.id)
    return frozenset(kept)


def _unchanged_existing(
    old_by_id: Mapping[str, Unit], new_by_id: Mapping[str, Unit]
) -> bool:
    return set(old_by_id).issubset(new_by_id) and all(
        not units_diff.changed_fields(old_u, new_by_id[ident], "status", "")
        for ident, old_u in old_by_id.items()
    )


def _added_under_run_policy(approval: Approval, current: Units) -> list[Unit] | None:
    """Newly added units if ``current`` is a valid additive Run policy
    revision of ``approval``, or None when owner confirmation is required."""
    policy = approval.units.run_policy
    old_by_id = {u.id: u for u in approval.units.units}
    new_by_id = {u.id: u for u in current.units}
    base_ok = (
        policy is not None
        and current.run_policy == policy
        and current.integrator_paths == approval.units.integrator_paths
        and current.integrator_config_writes == approval.units.integrator_config_writes
        and _unchanged_existing(old_by_id, new_by_id)
    )
    added = [u for u in current.units if u.id not in old_by_id] if base_ok else []
    if (
        not added
        or any(unit.config_writes for unit in added)
        or not all(
            run_policy.can_auto_approve_addition(policy, u.irreversibility, u.mode)
            for u in added
        )
    ):
        return None
    return added


def _try_run_policy_approval(
    repo: Path,
    run_id: str,
    approval: Approval,
    current: Units,
    now: float,
) -> bool:
    """Auto-approve an additive revision authorized by Run policy."""
    added = _added_under_run_policy(approval, current)
    if added is None:
        return False
    saved = _save_current_approval(
        _ApprovalRequest(
            repo,
            run_id,
            "run-policy additive auto-approval",
            now,
            expected=current,
            previous_sha=approval.plan_sha,
        )
    )
    if saved:
        folder = units_dir(repo, run_id)
        if folder is not None:
            from agent_ops import ledger

            for unit in added:
                ledger.append(
                    folder,
                    "policy-added",
                    now,
                    unit=unit.id,
                    mode=unit.mode,
                    irreversibility=unit.irreversibility,
                    plan_sha=current.plan_sha,
                )
    return saved


def _check_modules(repo: Path, found: Sequence[Unit]) -> None:
    """Refuse module names the repo's ``agent-practice-sprawl.toml`` does not declare.

    A unit whose module no path maps to could write nothing. Without a
    ``agent-practice-sprawl.toml`` every path is in ``unassigned``, the only valid name.
    """
    named = {
        name: unit.id
        for unit in found
        if not (is_read_only_mode(unit.mode) and not unit.modules)
        for name in unit.modules
    }
    if not named:
        return
    cfg = modules.load_modules(repo)
    if not cfg.available:
        raise ValueError(
            f"Cannot check the units' modules: {cfg.reason}. A parallel run "
            "needs agent-practice-sprawl.toml with modules and Agent Practice Sprawl "
            "on PATH."
        )
    unknown = sorted(name for name in named if name not in cfg.names)
    if not unknown:
        return
    listed = ", ".join(f"{name} (unit {named[name]})" for name in unknown)
    if cfg.state == "no-sprawl-toml":
        raise ValueError(
            f"Unknown modules: {listed}. {repo} has no agent-practice-sprawl.toml, so every "
            f"path is in the one module {modules.UNASSIGNED}. A parallel run "
            "needs agent-practice-sprawl.toml with modules."
        )
    known = ", ".join(sorted(cfg.names))
    raise ValueError(
        f"Unknown modules: {listed}. agent-practice-sprawl.toml declares: {known}."
    )


# ------------------------------------------------------------------ checking


def units_check(repo: Path, run_id: str) -> list[str]:
    """Every change since approval to a field other than ``status``.

    No approval, an unreadable ``units.json`` or a changed plan file each
    give one line too, so an empty list means the approved plan still holds.
    """
    current = load_units(repo, run_id)
    if current is None:
        return [f"units.json for run {run_id} is missing or unreadable."]
    approval = load_approval(run_id)
    if approval is None:
        return ["The plan has no recorded approval."]
    done = load_done(run_id, approval)
    lines = units_diff.drift(approval, current, done)
    raw = _plan_bytes(repo / current.plan)
    if raw is None:
        lines.append(f"The plan {current.plan} is missing or unreadable.")
    elif (sha := hashlib.sha256(raw).hexdigest()) != approval.plan_sha:
        lines.append(_revision_state(current, approval, raw, sha, done).held)
    return lines


def _planned(repo: Path, run_id: str, current: Units) -> tuple[Units, str] | None:
    """The units the plan file gives now, or None when it changed or broke."""
    try:
        raw = (repo / current.plan).read_bytes()
    except OSError:
        return None
    if hashlib.sha256(raw).hexdigest() != current.plan_sha:
        return None
    try:
        source = raw.decode(errors="replace")
        parsed = _parsed_revision(current, current.plan_sha, source)
        return replace(parsed, run=run_id), source
    except ValueError:
        return None


def _parsed_revision(current: Units, sha: str, source: str) -> Units:
    found, integrator, config_writes, policy = parse_plan_full(source)
    return Units(
        current.run,
        current.plan,
        sha,
        integrator,
        found,
        policy,
        config_writes,
    )


def _only_added_rows(approval: Approval, planned: Units, source: str) -> bool:
    before = approval.plan_source
    added = _added_under_run_policy(approval, planned)
    if before is None or added is None or approval.units.plan != planned.plan:
        return False
    from agent_ops.plan_source import only_inserted_unit_rows

    return only_inserted_unit_rows(before, source, {unit.id for unit in added})


def _may_record(
    request: _ApprovalRequest, prior: Approval | None, planned: Units, source: str
) -> bool:
    if request.require_missing:
        return not run_started(request.repo, request.run_id)
    if request.previous_sha is None:
        return True
    return (
        prior is not None
        and prior.plan_sha == request.previous_sha
        and _only_added_rows(prior, planned, source)
    )


def record_approval(
    repo: Path,
    run_id: str,
    prompt_text: str,
    now: float,
    *,
    expected: Units | None = None,
) -> bool:
    """Record the owner's approval of a revised plan.

    The owner's prompt, stripped of surrounding whitespace, must be
    ``approve``. The plan must not have changed since ``units init`` and
    ``units.json`` must match what the plan gives in every field but status.
    The caller has already established that the prompt came from the owner.
    """
    units = load_units(repo, run_id)
    if units is None or prompt_text.strip() != approve_phrase(units):
        return False
    return _save_current_approval(
        _ApprovalRequest(repo, run_id, prompt_text, now, expected=expected)
    )


def record_initial_approval(
    repo: Path, run_id: str, expected: Units, now: float
) -> bool:
    """Approve the exact first plan ``units init`` just parsed."""
    return _save_current_approval(
        _ApprovalRequest(
            repo,
            run_id,
            "initial units init",
            now,
            expected=expected,
            require_missing=True,
        )
    )


def approval_blocker(repo: Path, run_id: str, current: Units) -> str:
    """Why a typed ``approve`` would record nothing for these units, or ``""``."""
    try:
        _check_logs(repo, run_id)
    except ValueError as exc:
        return str(exc)
    planned = _planned(repo, run_id, current)
    if planned is None:
        return f"{current.plan} cannot be read as the plan units init took."
    if drift := diff_units(planned[0], current):
        return f"units.json differs from the plan: {'; '.join(drift)}. Run units init."
    started = [unit.id for unit in current.units if unit.status != "todo"]
    if started and not approval_recorded(repo, run_id):
        return (
            f"units {', '.join(started)} are past todo with no record of an "
            "approval. End this run and start a new one."
        )
    return ""


def approvable_plan(repo: Path, run_id: str, given: Path) -> Units | None:
    """What a typed ``approve`` would record after a refused init of ``given``."""
    state = plan_state(repo, run_id)
    if state.units is None or not state.confirmable:
        return None
    if _plan_bytes(given) is None or file_sha(given) != state.units.plan_sha:
        return None
    return state.units


def recover_initial_approval(repo: Path, run_id: str, now: float) -> bool:
    """Recover an old untouched initial plan, without replacing approval state."""
    current = load_units(repo, run_id)
    folder = units_dir(repo, run_id)
    if current is None or folder is None or _st.approval_exists(run_id):
        return False
    return _save_current_approval(
        _ApprovalRequest(
            repo,
            run_id,
            "recovered initial units init",
            now,
            expected=current,
            require_missing=True,
            recovery=True,
        )
    )


def _save_current_approval(request: _ApprovalRequest) -> bool:
    """Save the current plan after its integrity checks pass."""
    units_file = units_path(request.repo, request.run_id)
    if units_file is None:
        return False
    try:
        _check_logs(request.repo, request.run_id)
    except ValueError:
        return False  # an approval that cannot be recorded is not saved
    with file_lock(units_file):
        current = _st.units_at(units_file)
        outcome = _approval_outcome(request, current)
    if outcome is None:
        return False
    current, was_saved = outcome
    if was_saved:
        log_event(
            "plan-approved",
            run=request.run_id,
            plan_sha=current.plan_sha,
            prompt=request.prompt_text,
        )
    return True


def _approval_outcome(
    request: _ApprovalRequest, current: Units | None
) -> tuple[Units, bool] | None:
    """Save the approval under its lock and say whether it was newly saved."""
    if current is None or (
        request.expected is not None and current != request.expected
    ):
        return None
    snapshot = _planned(request.repo, request.run_id, current)
    if snapshot is None:
        return None
    planned, source = snapshot
    from agent_ops import plan_provenance

    with file_lock(approval_path(request.run_id)):
        held = load_approval(request.run_id)
        if not _may_record(request, held, planned, source):
            return None
        # An approved run has progress, also when its approval file is lost.
        unapproved = not approval_recorded(request.repo, request.run_id)
        early = [
            unit.id for unit in current.units if unit.status != "todo" and unapproved
        ]
        drift = diff_units(planned, current)
        if drift or early:
            log_event(
                "approval-refused",
                run=request.run_id,
                changes=drift,
                not_todo=early,
            )
            return None
        if held is not None and held.units == planned:
            return current, False
        _record_in_ledger(request, current)
        _st.save_approval(
            request.run_id,
            Approval(
                time=request.now,
                plan_sha=current.plan_sha,
                prompt=request.prompt_text,
                units=planned,
                units_sha=units_codec.sha_of(planned),
                skeleton_ack=None,
                plan_source=source,
                approval_commit=""
                if request.recovery
                else plan_provenance.capture(
                    request.repo, current.plan, current.plan_sha
                ),
            ),
        )
    return current, True


def _record_in_ledger(request: _ApprovalRequest, current: Units) -> None:
    """Written first: a crash before the save leaves the run needing the owner."""
    from agent_ops import ledger

    folder = units_dir(request.repo, request.run_id)
    if folder is not None:
        ledger.append_durable(
            folder,
            APPROVED,
            request.now,
            plan_sha=current.plan_sha,
            prompt=request.prompt_text,
        )


def _plan_bytes(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except OSError:
        return None


def _revision_delta(approval: Approval, current: Units, sha: str, source: str) -> str:
    from difflib import unified_diff

    previous = approval.plan_source
    source_delta = (
        "Approved plan source unavailable. An exact source diff requires bytes "
        f"matching the approved fingerprint {approval.plan_sha}."
    )
    if previous is not None:
        diff = "\n".join(
            unified_diff(
                previous.split("\n"),
                source.split("\n"),
                fromfile=approval.units.plan,
                tofile=current.plan,
                lineterm="",
            )
        )
        source_delta = (
            f"Source (table and prose) delta:\n{diff}"
            if diff
            else "Source text unchanged."
        )
    try:
        parsed = _parsed_revision(current, sha, source)
    except ValueError as exc:
        return f"Parsed scope unverifiable: {exc}\n{source_delta}"
    changes = diff_units(approval.units, replace(parsed, plan_sha=approval.plan_sha))
    scope = (
        "Parsed scope changed:\n" + "\n".join(changes)
        if changes
        else "Parsed scope unchanged. Prose can still change guarantees, permissions, or dependencies."
    )
    return f"{scope}\n{source_delta}"


def _revision_state(
    current: Units, approval: Approval, raw: bytes, sha: str, done: frozenset[str]
) -> PlanState:
    restore = (
        f"Restore the approved bytes at {approval.units.plan} and, if the revised plan was initialized, "
        "run `agent-ops units restore`."
    )
    if sha == approval.plan_sha and current.plan == approval.units.plan:
        return PlanState(
            "The approved plan bytes are back. Run `agent-ops units restore` "
            "to recover the approved units.",
            current,
            approval,
            done,
        )
    try:
        source = raw.decode()
    except UnicodeDecodeError:
        return PlanState(
            f"Plan fingerprint hold. Scope unverifiable: {current.plan} is not UTF-8. {restore}",
            current,
            approval,
            done,
        )
    previous = approval.plan_source
    if (
        previous is not None
        and current.plan == approval.units.plan
        and (previous.replace("\r\n", "\n") == source.replace("\r\n", "\n"))
    ):
        return PlanState(
            f"Mechanical fingerprint hold: LF/CRLF line endings changed in {current.plan}. "
            f"Parsed scope and prose unchanged. {restore}",
            current,
            approval,
            done,
        )
    delta = _revision_delta(approval, current, sha, source)
    initialized = sha == current.plan_sha
    review = (
        f"The revised plan is waiting for the owner's confirmation: {approve_phrase(current)}."
        if initialized
        else f"For an intentional revision run `agent-ops units init {current.plan}` before confirmation."
    )
    return PlanState(
        f"Plan fingerprint hold for {current.plan} ({approval.plan_sha} -> {sha}). "
        f"{restore} Route directives with verified prior authorization through a handoff. "
        f"Before escalating, have the division expert verify the scope and cite the "
        f"binding rule or owner record, affected action, and consequence. {review}\n{delta}",
        current,
        approval,
        done,
        confirmable=initialized,
    )


def plan_state(repo: Path, run_id: str) -> PlanState:
    """The plan's state for the hook, offering ``approve`` only where it records."""
    state = _compared_state(repo, run_id)
    if not state.confirmable or state.units is None:
        return state
    if why := approval_blocker(repo, run_id, state.units):
        held = f"Run {run_id}: the owner's confirmation cannot be recorded. {why}"
        return replace(state, held=held, confirmable=False)
    return state


def _compared_state(repo: Path, run_id: str) -> PlanState:
    """Compare the plan and ``units.json`` with the approval, for the hook.

    A pure read: it never deletes or writes anything. A plan file that is
    missing or changed since approval holds edits, and the approval and the
    ``units done`` records stay. Put back, the approved plan holds again; a
    new ``units init`` and confirmation of the revised plan replace them.
    """
    units = _st.units_at(units_path(repo, run_id))
    approval = load_approval(run_id)
    if units is None:
        remedy = (
            "Run `agent-ops units restore` to rewrite it from the approved copy."
            if approval is not None
            else "Run `agent-ops units init <plan.md>` again."
        )
        return PlanState(
            f"units.json for run {run_id} is missing or unreadable. {remedy}",
            None,
            approval,
        )
    raw = _plan_bytes(repo / units.plan)
    done = load_done(run_id, approval)
    if raw is None:
        held = (
            f"The plan {units.plan} is missing, perhaps because another branch "
            "is checked out. Put it back; the approval and done records are kept."
        )
        return PlanState(held, units, approval, done)
    current_sha = hashlib.sha256(raw).hexdigest()
    if approval is None:
        initialized = current_sha == units.plan_sha
        held = (
            f"Run {run_id} has no usable approval record, so the plan "
            f"{units.plan} is waiting for the owner's confirmation: "
            f"{approve_phrase(units)}"
            if initialized
            else f"The plan {units.plan} changed after `agent-ops units init`. "
            f"Run `agent-ops units init {units.plan}` to stage the new revision."
        )
        return PlanState(held, units, approval, done, confirmable=initialized)
    if current_sha != units.plan_sha or current_sha != approval.plan_sha:
        return _revision_state(units, approval, raw, current_sha, done)
    lines = units_diff.drift(approval, units, done)
    if lines:
        held = (
            f"units.json changed after approval: {'; '.join(lines)}. Only a "
            "unit's status may change, and only `agent-ops units done` sets "
            "done. Run `agent-ops units restore` to put back the approved units."
        )
        return PlanState(held, units, approval, done)
    return PlanState("", units, approval, done)


def record_consult(repo: Path, run_id: str, ruling: ConsultRuling) -> bool:
    """Record a consult ruling bound to the approved ``plan_sha``."""
    state = plan_state(repo, run_id)
    folder = units_dir(repo, run_id)
    if folder is None or state.approval is None:
        return False
    if not any(u.id == ruling.unit_id for u in state.approval.units.units):
        return False
    from agent_ops import ledger

    ledger.append(
        folder,
        "consult",
        ruling.now,
        unit=ruling.unit_id,
        verdict=ruling.verdict,
        plan_sha=state.approval.plan_sha,
        by=ruling.by,
        note=ruling.note,
    )
    if ruling.verdict == "block":
        req = BlockRequest(
            ruling.unit_id,
            ruling.note or "consult block",
            ruling.by,
            ruling.now,
            consult=True,
        )
        _ = block_unit(repo, run_id, req)
    return True


def _keep_done(run_id: str, kept: Collection[str]) -> None:
    """Drop every ``units done`` record but those of ``kept`` units."""
    path = done_path(run_id)
    with file_lock(path):
        data = load_object(path)
        if data is None:
            return
        left = {key: value for key, value in data.items() if key in kept}
        if not left:
            path.unlink(missing_ok=True)
        elif len(left) != len(data):
            atomic_write(path, json.dumps(left, indent=1))


def record_done(run_id: str, unit_id: str, check: Sequence[str], now: float) -> None:
    """Keep the proof that a unit's approved check passed. Only ``units done``
    calls this, after the check exited 0."""
    path = done_path(run_id)
    with file_lock(path):
        data = read_json_object_strict(path)
        data[unit_id] = {"time": now, "exit": 0, "check": list(check)}
        atomic_write(path, json.dumps(data, indent=1))


def _consult_event_state(entry: ledger.Entry) -> bool | None:
    verdict = entry.fields.get("verdict")
    if entry.kind == "consult-block" or (
        entry.kind == "consult" and verdict == "block"
    ):
        return True
    if entry.kind == "unblock" or (entry.kind == "consult" and verdict == "approve"):
        return False
    return None


def is_consult_blocked(repo: Path, run_id: str, unit_id: str) -> bool:
    """Whether ``unit_id``'s latest block/unblock event was a consult block."""
    folder = units_dir(repo, run_id)
    if folder is None:
        return False
    from agent_ops import ledger

    states = [
        state
        for entry in ledger.read(folder)
        if entry.fields.get("unit") == unit_id
        and (state := _consult_event_state(entry)) is not None
    ]
    return states[-1] if states else False


def needs_consult(repo: Path, run_id: str, unit: Unit, plan_sha: str) -> bool:
    """Whether ``unit`` requires a consult approval before spawning."""
    _ = plan_sha
    if unit.irreversibility >= 3:
        return True
    folder = None if unit.mode == "research" else units_dir(repo, run_id)
    from agent_ops import ledger

    return folder is not None and any(
        e.kind == "policy-added" and e.fields.get("unit") == unit.id
        for e in ledger.read(folder)
    )


def consult_satisfied(repo: Path, run_id: str, unit_id: str, plan_sha: str) -> bool:
    """Whether the latest consult ruling for ``(unit_id, plan_sha)`` approved."""
    folder = units_dir(repo, run_id)
    if folder is None:
        return False
    latest: object = None
    from agent_ops import ledger

    for entry in ledger.read(folder):
        if (
            entry.kind == "consult"
            and entry.fields.get("unit") == unit_id
            and entry.fields.get("plan_sha") == plan_sha
        ):
            latest = entry.fields.get("verdict")
    return latest == "approve"


def check_unblock_allowed(
    repo: Path,
    run_id: str,
    unit_id: str,
    by: str,
    allowed: Collection[str],
) -> None:
    """Raise PermissionError when ``by`` cannot lift a consult block."""
    if is_consult_blocked(repo, run_id, unit_id) and by not in allowed:
        raise PermissionError(
            f"Unit {unit_id} is consult-blocked; only the recorded consult "
            "session or the owner may unblock it."
        )

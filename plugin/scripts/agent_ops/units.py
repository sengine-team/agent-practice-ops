"""Units of a parallel run, the owner's approval of the plan, and the skeleton.

A run gets units when ``agent-ops units init <plan.md>`` reads the plan's
``## Units`` table. Its columns are ``id | title | modules | depends_on |
skeleton | check``: lists are comma-separated, ``-`` or empty means none,
``skeleton`` is yes, no, true or false, and ``check`` is one command in
backticks, split like a shell would. An optional ``## Integrator paths``
bullet list names the files only the integrator writes. Config files need an
exact path in a unit's ``config_writes`` column or in ``## Integrator config
writes``.

``units.json`` lives in the repo's git common dir, at
``<common>/agent-ops/<run_id>/units.json``, so every worktree sees one copy.
The approval does not: it lives in the state folder, which the hook owns, as
``runs/<run_id>/approval.json``. That file holds the approval time, the plan's
sha, the authorization source, and a copy of the approved units and their
sha, plus the approved plan source for revision diffs. Older records may
lack the source or contain ``skeleton_ack``.

After approval only a unit's ``status`` may change. ``units_check`` lists
every other change, and the hook holds edits while there is one. A unit
counts as done only when ``agent-ops units done`` ran its approved check and
it passed: that command keeps a record in ``runs/<run_id>/done.json``, and a
``done`` status without a record holds the plan like any other change.
"""

from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass, field, fields, replace
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from agent_ops import ledger, modules, paths, run_policy
from agent_ops.gitrun import run_git
from agent_ops.jsontypes import JsonObject, is_list, loads_object
from agent_ops.plan_source import (
    only_inserted_unit_rows,
)
from agent_ops.plan_source import (
    parse_plan as parse_plan,
)
from agent_ops.plan_source import (
    parse_plan_full as parse_plan_full,
)
from agent_ops.runs import atomic_write, file_lock, log_event
from agent_ops.tiers import (
    DEFAULT_IRREVERSIBILITY,
    DEFAULT_MODE,
    DEFAULT_TIER,
    is_read_only_mode,
    parse_irreversibility,
    parse_mode,
    parse_tier,
)
from agent_ops.unit_rows import UNIT_ID as UNIT_ID
from agent_ops.unit_rows import UNIT_ID_RULE as UNIT_ID_RULE
from agent_ops.unit_rows import Unit as Unit
from agent_ops.unit_rows import UnitStatus as UnitStatus
from agent_ops.unit_rows import validate_config_writes

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping, Sequence

    from agent_ops.run_policy import RunPolicy

ConsultVerdict = Literal["approve", "block"]
STATUSES: tuple[UnitStatus, ...] = ("todo", "claimed", "done", "blocked")
UNITS_FILE = "units.json"
APPROVAL_FILE = "approval.json"
DONE_FILE = "done.json"
STORE = "agent-ops"  # the folder in the git common dir


@dataclass
class Units:
    """The contents of ``units.json``."""

    run: str
    plan: str  # relative to the units repo
    plan_sha: str
    integrator_paths: list[str]
    units: list[Unit]
    run_policy: RunPolicy | None = None
    integrator_config_writes: list[str] = field(default_factory=list)


@dataclass
class Approval:
    """The owner's approval of a plan, kept only in the state folder."""

    time: float
    plan_sha: str
    prompt: str
    units: Units
    units_sha: str
    skeleton_ack: float | None = None
    plan_source: str | None = None


@dataclass(frozen=True)
class _ApprovalRequest:
    """The fixed facts required to record one plan authorization."""

    repo: Path
    run_id: str
    prompt_text: str
    now: float
    expected: Units | None = None
    require_missing: bool = False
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


# ---------------------------------------------------------------- locations


def _git(cwd: Path, *args: str) -> str | None:
    found = run_git(str(cwd), *args)
    if found is None:
        return None
    return found.strip() or None


def git_toplevel(folder: Path) -> Path | None:
    """The working tree that holds ``folder``, or None outside git."""
    found = _git(folder, "rev-parse", "--show-toplevel")
    return Path(found) if found is not None else None


# One hook call is one process, so this keeps each answer for one call.
_STORES: dict[Path, Path] = {}


def store_dir(repo: Path) -> Path | None:
    """``<git common dir>/agent-ops``, or None when git can't say."""
    known = _STORES.get(repo)
    if known is not None:
        return known
    found = _git(repo, "rev-parse", "--git-common-dir")
    if found is None:
        return None
    common = Path(found)
    if not common.is_absolute():
        common = repo / common
    store = common.resolve() / STORE
    _STORES[repo] = store
    return store


def main_checkout(repo: Path) -> Path:
    """The folder that holds the repo's ``.git``; ``repo`` when git can't say,
    or when the common dir is not a ``.git`` folder (a bare repo)."""
    store = store_dir(repo)
    common = store.parent if store is not None else None
    if common is not None and common.name == ".git":
        return common.parent
    return repo


def units_dir(repo: Path, run_id: str) -> Path | None:
    """``<git common dir>/agent-ops/<run_id>``, or None when git can't say."""
    store = store_dir(repo)
    return store / run_id if store is not None else None


def units_path(repo: Path, run_id: str) -> Path | None:
    folder = units_dir(repo, run_id)
    return folder / UNITS_FILE if folder is not None else None


def approval_path(run_id: str) -> Path:
    return paths.run_dir(run_id) / APPROVAL_FILE


def done_path(run_id: str) -> Path:
    return paths.run_dir(run_id) / DONE_FILE


def file_sha(path: Path) -> str | None:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


def approve_phrase(units: Units) -> str:
    """The short confirmation for a revised plan."""
    _ = units
    return "approve"


# ------------------------------------------------------------------- reading


def _load_object(path: Path) -> JsonObject | None:
    try:
        text = path.read_text()
    except OSError:
        return None
    return loads_object(text)


def _text(data: Mapping[str, object], key: str) -> str:
    value = data.get(key)
    if not isinstance(value, str):
        raise ValueError(key)
    return value


def _texts(data: Mapping[str, object], key: str) -> list[str]:
    value = data.get(key)
    if not is_list(value):
        raise ValueError(key)
    found = [item for item in value if isinstance(item, str)]
    if len(found) != len(value):
        raise ValueError(key)
    return found


def _config_writes(data: Mapping[str, object], key: str) -> list[str]:
    try:
        return validate_config_writes(_texts(data, key)) if key in data else []
    except ValueError as exc:
        raise ValueError(key) from exc


def _number(data: Mapping[str, object], key: str) -> float:
    value = data.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(key)
    return float(value)


def _status(value: object) -> UnitStatus:
    for status in STATUSES:
        if value == status:
            return status
    raise ValueError("status")


def _unit_from(raw: object) -> Unit:
    if not isinstance(raw, JsonObject):
        raise ValueError("unit")
    skeleton = raw.get("skeleton")
    if not isinstance(skeleton, bool):
        raise ValueError("skeleton")
    tier_raw = raw.get("tier")
    mode_raw = raw.get("mode")
    rev_raw = raw.get("irreversibility")
    tier = DEFAULT_TIER if tier_raw is None else parse_tier(str(tier_raw))
    mode = DEFAULT_MODE if mode_raw is None else parse_mode(str(mode_raw))
    rev = DEFAULT_IRREVERSIBILITY if rev_raw is None else parse_irreversibility(rev_raw)
    config_writes = _config_writes(raw, "config_writes")
    return Unit(
        id=_text(raw, "id"),
        title=_text(raw, "title"),
        modules=_texts(raw, "modules"),
        depends_on=_texts(raw, "depends_on"),
        skeleton=skeleton,
        check=_texts(raw, "check"),
        status=_status(raw.get("status")),
        tier=tier,
        mode=mode,
        irreversibility=rev,
        config_writes=config_writes,
    )


def _units_from(data: Mapping[str, object]) -> Units:
    rows = data.get("units")
    if not is_list(rows):
        raise ValueError("units")
    raw_policy = data.get("run_policy")
    policy = None if raw_policy is None else run_policy.from_dict(raw_policy)
    integrator_config_writes = _config_writes(data, "integrator_config_writes")
    return Units(
        run=_text(data, "run"),
        plan=_text(data, "plan"),
        plan_sha=_text(data, "plan_sha"),
        integrator_paths=_texts(data, "integrator_paths"),
        units=[_unit_from(row) for row in rows],
        run_policy=policy,
        integrator_config_writes=integrator_config_writes,
    )


def _unit_dict(unit: Unit) -> dict[str, object]:
    out: dict[str, object] = {
        "id": unit.id,
        "title": unit.title,
        "modules": list(unit.modules),
        "depends_on": list(unit.depends_on),
        "skeleton": unit.skeleton,
        "check": list(unit.check),
        "status": unit.status,
    }
    if unit.tier != DEFAULT_TIER:
        out["tier"] = unit.tier
    if unit.mode != DEFAULT_MODE:
        out["mode"] = unit.mode
    if unit.irreversibility != DEFAULT_IRREVERSIBILITY:
        out["irreversibility"] = unit.irreversibility
    if unit.config_writes:
        out["config_writes"] = list(unit.config_writes)
    return out


def _units_dict(units: Units) -> dict[str, object]:
    out: dict[str, object] = {
        "run": units.run,
        "plan": units.plan,
        "plan_sha": units.plan_sha,
        "integrator_paths": list(units.integrator_paths),
        "units": [_unit_dict(unit) for unit in units.units],
    }
    if units.run_policy is not None:
        out["run_policy"] = run_policy.to_dict(units.run_policy)
    if units.integrator_config_writes:
        out["integrator_config_writes"] = list(units.integrator_config_writes)
    return out


def _units_json(units: Units) -> str:
    data = _units_dict(units)
    ordered: dict[str, object] = {
        "run": data["run"],
        "plan": data["plan"],
        "plan_sha": data["plan_sha"],
        "approved": None,  # approval lives in the state folder, never here
        "integrator_paths": data["integrator_paths"],
        "units": data["units"],
    }
    if "run_policy" in data:
        ordered["run_policy"] = data["run_policy"]
    if "integrator_config_writes" in data:
        ordered["integrator_config_writes"] = data["integrator_config_writes"]
    return json.dumps(ordered, indent=1)


def _sha_of(units: Units) -> str:
    text = json.dumps(_units_dict(units), sort_keys=True)
    return hashlib.sha256(text.encode()).hexdigest()


def _units_at(path: Path | None) -> Units | None:
    data = _load_object(path) if path is not None else None
    if data is None:
        return None
    try:
        return _units_from(data)
    except ValueError:
        return None


def load_units(repo: Path, run_id: str) -> Units | None:
    """A run's ``units.json``, or None when missing or malformed."""
    return _units_at(units_path(repo, run_id))


def save_units(repo: Path, run_id: str, units: Units) -> None:
    path = units_path(repo, run_id)
    if path is None:
        raise ValueError(f"{repo} is not a git repo")
    with file_lock(path):
        atomic_write(path, _units_json(units))


class InitRefused(ValueError):
    """``units init`` would throw away a run's progress or move its units."""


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
    install_units(repo, plan, now=now)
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


def install_units(repo: Path, units: Units, *, now: float | None = None) -> None:
    """Install the validated plan for a declared run, preserving approved progress."""
    run_id = units.run
    approval = load_approval(run_id)
    if approval is not None and approval.plan_sha == units.plan_sha:
        raise InitRefused(
            f"Run {run_id}: the plan is approved and unchanged, so units init "
            "would only reset its progress. To repair units.json, run "
            "`agent-ops units restore`."
        )
    path = units_path(repo, run_id)
    if path is None:
        raise ValueError(f"{repo} is not a git repo")
    with file_lock(path):
        previous = _units_at(path)
        kept = _keep_progress(units, previous, approval)
        atomic_write(path, _units_json(units))
    _keep_done(run_id, kept)
    stamp = now if now is not None else time.time()
    if previous is None and approval is None:
        _ = record_initial_approval(repo, run_id, units, stamp)
    elif approval is not None:
        _try_run_policy_approval(repo, run_id, approval, units, stamp)


def _auth_key(unit: Unit) -> tuple[object, ...]:
    """Authorization-relevant fields whose change invalidates prior progress."""
    return (
        tuple(unit.check),
        tuple(unit.modules),
        tuple(unit.config_writes),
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
        not _changed_fields(old_u, new_by_id[ident], "status", "")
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


def _keep_done(run_id: str, kept: Collection[str]) -> None:
    """Drop every ``units done`` record but those of ``kept`` units."""
    path = done_path(run_id)
    with file_lock(path):
        data = _load_object(path)
        if data is None:
            return
        left = {key: value for key, value in data.items() if key in kept}
        if not left:
            path.unlink(missing_ok=True)
        elif len(left) != len(data):
            atomic_write(path, json.dumps(left, indent=1))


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


def load_approval(run_id: str) -> Approval | None:
    """The recorded approval, or None when there is none or it is unreadable."""
    data = _load_object(approval_path(run_id))
    if data is None:
        return None
    approved = data.get("units")
    ack = data.get("skeleton_ack")
    source = data.get("plan_source")
    try:
        if not isinstance(approved, JsonObject):
            raise ValueError("units")
        approval = Approval(
            time=_number(data, "time"),
            plan_sha=_text(data, "plan_sha"),
            prompt=_text(data, "prompt"),
            units=_units_from(approved),
            units_sha=_text(data, "units_sha"),
            skeleton_ack=None if ack is None else _number(data, "skeleton_ack"),
            plan_source=source if isinstance(source, str) else None,
        )
    except ValueError:
        return None
    if approval.units_sha != _sha_of(approval.units):
        return None  # an approved copy edited by hand is no approval
    if (
        isinstance(source, str)
        and hashlib.sha256(source.encode(errors="surrogatepass")).hexdigest()
        != approval.plan_sha
    ):
        approval.plan_source = None
    return approval


def _save_approval(run_id: str, approval: Approval) -> None:
    payload = {
        "time": approval.time,
        "plan_sha": approval.plan_sha,
        "prompt": approval.prompt,
        "units": _units_dict(approval.units),
        "units_sha": approval.units_sha,
        "skeleton_ack": approval.skeleton_ack,
        "plan_source": approval.plan_source,
    }
    atomic_write(approval_path(run_id), json.dumps(payload, indent=1))


# ------------------------------------------------------------------ checking


def plan_changed(repo: Path, units: Units) -> bool:
    """Whether the plan file differs from the one ``units init`` read."""
    return file_sha(repo / units.plan) != units.plan_sha


def _changed_fields(
    before: Units | Unit, after: Units | Unit, skip: str, prefix: str
) -> list[str]:
    """One line per field of two like records that differs, except ``skip``."""
    lines: list[str] = []
    for spec in fields(before):
        if spec.name == skip:
            continue
        old, new = getattr(before, spec.name), getattr(after, spec.name)
        if old != new:
            lines.append(f"{prefix}{spec.name} changed from {old!r} to {new!r}")
    return lines


def diff_units(approved: Units, current: Units) -> list[str]:
    """One line per change to a field other than a unit's ``status``."""
    lines = _changed_fields(approved, current, "units", "")
    old = {unit.id: unit for unit in approved.units}
    new: dict[str, Unit] = {}
    for unit in current.units:
        if unit.id in new:
            lines.append(f"unit {unit.id} appears twice")
        new[unit.id] = unit
    lines.extend(
        f"unit {ident} was removed: {replace(unit, status='todo')!r}"
        for ident, unit in old.items()
        if ident not in new
    )
    lines.extend(
        f"unit {ident} was added: {replace(unit, status='todo')!r}"
        for ident, unit in new.items()
        if ident not in old
    )
    old_order = [ident for ident in old if ident in new]
    new_order = [ident for ident in new if ident in old]
    if old_order != new_order:
        lines.append(f"existing unit order changed from {old_order!r} to {new_order!r}")
    for ident, before_unit in old.items():
        after_unit = new.get(ident)
        if after_unit is None:
            continue
        lines.extend(
            _changed_fields(before_unit, after_unit, "status", f"unit {ident}: ")
        )
    return lines


def load_done(run_id: str, approval: Approval | None) -> frozenset[str]:
    """The units whose approved check passed under ``units done``.

    A record counts only when the check it ran is the unit's check in the
    approved copy, so a record from an earlier plan or init never does.
    """
    data = _load_object(done_path(run_id))
    if data is None or approval is None:
        return frozenset()
    checks = {unit.id: unit.check for unit in approval.units.units}
    return frozenset(
        key
        for key, value in data.items()
        if isinstance(value, JsonObject)
        and key in checks
        and value.get("check") == checks[key]
    )


def record_done(run_id: str, unit_id: str, check: Sequence[str], now: float) -> None:
    """Keep the proof that a unit's approved check passed. Only ``units done``
    calls this, after the check exited 0."""
    path = done_path(run_id)
    with file_lock(path):
        data = _load_object(path) or JsonObject()
        data[unit_id] = {"time": now, "exit": 0, "check": list(check)}
        atomic_write(path, json.dumps(data, indent=1))


def _drift(approval: Approval, current: Units, done: frozenset[str]) -> list[str]:
    """Changes since approval: any field but status, and a done unit with no
    passing ``units done`` record."""
    lines = diff_units(approval.units, current)
    lines.extend(
        f"unit {unit.id}: status is done, but no `agent-ops units done` passed"
        for unit in current.units
        if unit.status == "done" and unit.id not in done
    )
    return lines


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
    lines = _drift(approval, current, done)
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
    return only_inserted_unit_rows(before, source, {unit.id for unit in added})


def _may_record(
    request: _ApprovalRequest, prior: Approval | None, planned: Units, source: str
) -> bool:
    if request.require_missing:
        return prior is None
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


def recover_initial_approval(repo: Path, run_id: str, now: float) -> bool:
    """Recover an old untouched initial plan, without replacing approval state."""
    path = approval_path(run_id)
    current = load_units(repo, run_id)
    folder = units_dir(repo, run_id)
    if current is None or path.exists() or folder is None:
        return False
    if any(entry.kind == "plan-approved" for entry in ledger.read(folder)):
        return False
    return _save_current_approval(
        _ApprovalRequest(
            repo,
            run_id,
            "recovered initial units init",
            now,
            expected=current,
            require_missing=True,
        )
    )


def _save_current_approval(request: _ApprovalRequest) -> bool:
    """Save the current plan after its integrity checks pass."""
    units_file = units_path(request.repo, request.run_id)
    if units_file is None:
        return False
    with file_lock(units_file):
        current = _units_at(units_file)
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
    with file_lock(approval_path(request.run_id)):
        held = load_approval(request.run_id)
        if not _may_record(request, held, planned, source):
            return None
        early = [
            unit.id for unit in current.units if unit.status != "todo" and held is None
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
        _save_approval(
            request.run_id,
            Approval(
                time=request.now,
                plan_sha=current.plan_sha,
                prompt=request.prompt_text,
                units=planned,
                units_sha=_sha_of(planned),
                skeleton_ack=None,
                plan_source=source,
            ),
        )
    return current, True


def done_units(units: Units, done: Collection[str]) -> set[str]:
    """Units marked done that also have a passing ``units done`` record."""
    return {u.id for u in units.units if u.status == "done" and u.id in done}


def skeleton_merged(units: Units, merged: Collection[str]) -> bool:
    """Whether every skeleton unit is merged (``integration.merged_units``)."""
    return all(unit.id in merged for unit in units.units if unit.skeleton)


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
    """Compare the plan and ``units.json`` with the approval, for the hook.

    A pure read: it never deletes or writes anything. A plan file that is
    missing or changed since approval holds edits, and the approval and the
    ``units done`` records stay. Put back, the approved plan holds again; a
    new ``units init`` and confirmation of the revised plan replace them.
    """
    units = _units_at(units_path(repo, run_id))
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
            "The revised plan is waiting for the owner's confirmation: "
            f"{approve_phrase(units)}"
            if initialized
            else f"The plan {units.plan} changed after `agent-ops units init`. "
            f"Run `agent-ops units init {units.plan}` to stage the new revision."
        )
        return PlanState(held, units, approval, done, confirmable=initialized)
    if current_sha != units.plan_sha or current_sha != approval.plan_sha:
        return _revision_state(units, approval, raw, current_sha, done)
    lines = _drift(approval, units, done)
    if lines:
        held = (
            f"units.json changed after approval: {'; '.join(lines)}. Only a "
            "unit's status may change, and only `agent-ops units done` sets "
            "done. Run `agent-ops units restore` to put back the approved units."
        )
        return PlanState(held, units, approval, done)
    return PlanState("", units, approval, done)


def skeleton_open(
    units: Units, now: float, approval: Approval, merged: Collection[str]
) -> bool:
    """Whether units beyond the skeleton may be claimed after it is merged."""
    _ = (now, approval)
    return skeleton_merged(units, merged)


def satisfied_deps(
    units: Units, merged: Collection[str], done: Collection[str] = ()
) -> frozenset[str]:
    """Units that satisfy ``depends_on``: merged writable units plus done
    read-only units (which produce findings rather than merge commits)."""
    ready = set(merged)
    for unit in units.units:
        if is_read_only_mode(unit.mode) and unit.id in done:
            ready.add(unit.id)
    return frozenset(ready)


def claimable(
    units: Units,
    now: float,
    approval: Approval | None,
    merged: Collection[str],
    done: Collection[str] = (),
) -> list[str]:
    """The ids of units that may be claimed now, in plan order.

    ``merged`` is ``integration.merged_units``'s result. Writable units must
    be merged before dependents start; read-only units satisfy dependencies
    once they have a passing ``units done`` record in ``done``. Nothing is
    claimable before approval. Units that are not the skeleton wait until
    every skeleton unit is satisfied.
    """
    if approval is None:
        return []
    finished = satisfied_deps(units, merged, done)
    open_rest = skeleton_open(units, now, approval, finished)
    return [
        unit.id
        for unit in units.units
        if unit.status == "todo"
        and all(need in finished for need in unit.depends_on)
        and (unit.skeleton or open_rest)
    ]


def restore_units(repo: Path, run_id: str, claimed: Collection[str]) -> Units | None:
    """Rewrite ``units.json`` from the approved copy; None before approval.

    A unit is ``done`` only with a passing ``units done`` record, and
    ``claimed`` only when it is in ``claimed``, the units with a live claim
    file. Any other unit keeps a current ``blocked`` status, or is ``todo``.
    """
    approval = load_approval(run_id)
    path = units_path(repo, run_id)
    if approval is None or path is None:
        return None
    done = load_done(run_id, approval)
    with file_lock(path):
        current = _units_at(path)
        now_status: dict[str, UnitStatus] = {}
        if current is not None:
            now_status = {u.id: u.status for u in current.units}
        rows: list[Unit] = []
        for unit in approval.units.units:
            status: UnitStatus = "todo"
            if unit.id in done:
                status = "done"
            elif unit.id in claimed:
                status = "claimed"
            elif now_status.get(unit.id) == "blocked":
                status = "blocked"
            rows.append(replace(unit, status=status))
        restored = replace(approval.units, units=rows)
        atomic_write(path, _units_json(restored))
    log_event("units-restored", run=run_id)
    return restored


def is_consult_blocked(repo: Path, run_id: str, unit_id: str) -> bool:
    """Whether ``unit_id``'s latest block/unblock event was a consult block."""
    folder = units_dir(repo, run_id)
    if folder is None:
        return False
    blocked = False
    for entry in ledger.read(folder):
        if entry.fields.get("unit") != unit_id:
            continue
        if entry.kind == "consult-block" or (
            entry.kind == "consult" and entry.fields.get("verdict") == "block"
        ):
            blocked = True
        elif entry.kind == "unblock" or (
            entry.kind == "consult" and entry.fields.get("verdict") == "approve"
        ):
            blocked = False
    return blocked


def needs_consult(repo: Path, run_id: str, unit: Unit, plan_sha: str) -> bool:
    """Whether ``unit`` requires a consult approval before spawning."""
    _ = plan_sha
    if unit.irreversibility >= 3:
        return True
    folder = None if unit.mode == "research" else units_dir(repo, run_id)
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
    for entry in ledger.read(folder):
        if (
            entry.kind == "consult"
            and entry.fields.get("unit") == unit_id
            and entry.fields.get("plan_sha") == plan_sha
        ):
            latest = entry.fields.get("verdict")
    return latest == "approve"


@dataclass(frozen=True)
class ConsultRuling:
    """One consult verdict bound to a unit and timestamp."""

    unit_id: str
    verdict: ConsultVerdict
    by: str
    now: float
    note: str = ""


@dataclass(frozen=True)
class BlockRequest:
    """One block action against a unit."""

    unit_id: str
    reason: str
    by: str
    now: float
    consult: bool = False


def _transition_status(
    repo: Path,
    run_id: str,
    unit_id: str,
    new_status: UnitStatus,
    *,
    only_from: UnitStatus | None = None,
) -> tuple[UnitStatus, Path] | None:
    path = units_path(repo, run_id)
    folder = units_dir(repo, run_id)
    if path is None or folder is None:
        return None
    with file_lock(path):
        found = load_units(repo, run_id)
        row = next((u for u in found.units if u.id == unit_id), None) if found else None
        if found is None or row is None:
            return None
        before = row.status
        if only_from is not None and before != only_from:
            return before, folder
        row.status = new_status
        atomic_write(path, _units_json(found))
    return before, folder


def record_consult(repo: Path, run_id: str, ruling: ConsultRuling) -> bool:
    """Record a consult ruling bound to the approved ``plan_sha``."""
    state = plan_state(repo, run_id)
    folder = units_dir(repo, run_id)
    if folder is None or state.approval is None:
        return False
    if not any(u.id == ruling.unit_id for u in state.approval.units.units):
        return False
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


def block_unit(repo: Path, run_id: str, req: BlockRequest) -> UnitStatus | None:
    """Mark ``req.unit_id`` blocked under the units lock and log the reason."""
    done = _transition_status(repo, run_id, req.unit_id, "blocked")
    if done is None:
        return None
    before, folder = done
    ledger.append(
        folder,
        "consult-block" if req.consult else "blocked",
        req.now,
        unit=req.unit_id,
        by=req.by,
        reason=req.reason,
        text=req.reason,
    )
    return before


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


def unblock(
    repo: Path, run_id: str, unit_id: str, by: str, now: float
) -> UnitStatus | None:
    """Put a ``blocked`` unit back to ``todo`` under the units lock, and note
    it in the ledger. Returns the unit's status before, or None for unknown."""
    done = _transition_status(repo, run_id, unit_id, "todo", only_from="blocked")
    if done is None:
        return None
    before, folder = done
    if before == "blocked":
        ledger.append(folder, "unblock", now, unit=unit_id, by=by)
        log_event("unit-unblocked", run=run_id, unit=unit_id, by=by)
    return before


def set_status(repo: Path, run_id: str, unit_id: str, status: UnitStatus) -> bool:
    """Change one unit's status under the units lock; False when it is unknown."""
    path = units_path(repo, run_id)
    if path is None:
        return False
    with file_lock(path):
        units = load_units(repo, run_id)
        if units is None:
            return False
        for unit in units.units:
            if unit.id == unit_id:
                unit.status = status
                atomic_write(path, _units_json(units))
                return True
    return False

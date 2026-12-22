"""The integrator's merge queue: merge done units into the run's integration
branch, check each merge, and back out the ones that fail.

``integrate`` trusts neither ``units.json`` nor ``done.json`` alone. It
refuses to run while the plan is held (``units.plan_state``), and it parses
the plan file again and refuses unless its sha and units match the approved
copy. Each unit's modules, check and dependencies come from that approved
copy.

A unit is merged when it is done (status ``done`` and a passing ``units
done`` record), not merged yet, and every unit it depends on is merged:
producers before consumers. Merged units are ``merged`` entries in the
ledger, whose commit must still be on the integration branch; the unit's
status stays ``done``.

All work happens in the integrator's own worktree,
``<repo>/.worktrees/run-<id>-integration``, on ``run/<id>/integration``.
A run that is killed mid-merge leaves a ``merging`` entry; the next run
backs that merge out and merges the unit again (see ``_recover``).
Before every merge and every reset, ``HEAD`` must be that branch and the
worktree free of tracked changes (untracked build output is
ignored, then removed after the checks), or nothing is done. For each unit:

1. The diff of its branch since it left the integration branch may touch
   only its bound files or, for an unbound run, its modules and their tests.
   Integrator paths are reserved. Module scope requires a usable Sprawl map.
   An open merge hold on the run or unit branch leaves the unit waiting.
2. ``git merge --no-ff``. A conflict is aborted.
3. The unit's approved check, then the repo-level checks, run in the
   worktree. On a failure the branch is reset to the commit before the merge.

A unit that fails a step is marked ``blocked``, with the reason, paths or
the tail of the failing output in a ``blocked`` ledger entry. The queue
stops at the first failure unless ``keep_going`` is set. The integrator never
touches the main checkout or the main branch, and never pushes.
"""

from __future__ import annotations

import fcntl
import hashlib
import os
import subprocess
import time
from contextlib import contextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from agent_ops import claims, ledger, modules, units
from agent_ops.commands import make_runner
from agent_ops.git_merge_diagnostics import merge_commit, merge_failure
from agent_ops.integration import (
    IntegrationError,
    ensure_integration,
    exclude_worktrees,
    integration_branch,
    integrator_worktree,
    unit_branch,
    unit_worktree,
)
from agent_ops.ledger import BLOCKED, INTERRUPTED, MERGE_FAILED, MERGED, MERGING
from agent_ops.runs import DIR_MODE, FILE_MODE, load_run, log_event
from agent_ops.tiers import is_read_only_mode

if TYPE_CHECKING:
    from collections.abc import Collection, Generator, Mapping, Sequence
    from pathlib import Path

    from agent_ops.commands import Runner
    from agent_ops.units import Approval, Unit
    from agent_ops.verification_gates import PlanClaim

type Outcome = Literal["merged", "blocked", "waiting"]
type BlockReason = Literal[
    "scope", "conflict", "hook", "merge", "check", "branch", "interrupted"
]

OUTPUT_TAIL = 4000  # characters of failing output kept in the ledger
CHECK_SECONDS = 3600.0
LOCK_FILE = "integrate.lock"
INTEGRATOR_LINE = "Integrator for run"
STOPPED = "stopped after an earlier failure; run again with --continue to go on"


class IntegrateError(RuntimeError):
    """The integrator refused to run; nothing more was merged or reset."""


@dataclass(frozen=True)
class MergeResult:
    """What happened to one unit."""

    unit: str
    outcome: Outcome
    reason: str = ""
    commit: str = ""  # the integration tip after a merge
    paths: tuple[str, ...] = ()


@dataclass(frozen=True)
class _Context:
    """What every merge of one ``integrate`` call needs."""

    repo: Path
    run_id: str
    tree: Path
    folder: Path
    approval: Approval
    cfg: modules.ModuleMap | None
    file_scopes: Mapping[str, frozenset[str]] | None
    checks: Sequence[Sequence[str]]
    git: Runner
    git_override: Runner | None
    now: float
    report: str  # the run's report, which no unit's scope covers


def integrator_line(run_id: str, session: str | None) -> str:
    """The line ``agent-ops integrate`` prints once it ran; the hook reads it
    to record the session whose shell ran it (R12)."""
    who = f"session {session}" if session else "the session that ran this command"
    return f"{INTEGRATOR_LINE} {run_id}: {who}."


def integrator_refusal(
    repo: Path, run_id: str, current: str | None, session: str
) -> str | None:
    """Why ``session`` may not be the run's integrator, or None when it may.

    A run has one integrator: another recorded session keeps the role until
    the owner runs ``agent-ops integrator reset``. A session that ever held
    a claim in the run, by the ledger's ``claim`` and ``takeover`` entries,
    is a worker and never integrates, since the integrator is exempt from
    the scope gate.
    """
    if current is not None and current != session:
        return (
            f"Run {run_id} already has integrator session {current}. The owner "
            f"can clear it with `agent-ops integrator reset {run_id}`."
        )
    folder = units.units_dir(repo, run_id)
    if folder is None:
        return f"{repo} is not a git repo."
    for entry in ledger.read(folder):
        if (
            entry.kind in ("claim", "takeover")
            and entry.fields.get("holder") == session
        ):
            unit = entry.fields.get("unit")
            return (
                f"Session {session} held a claim on unit {unit} in run {run_id}; "
                "a worker does not integrate. Run agent-ops integrate from "
                "another session."
            )
    return None


def describe(result: MergeResult) -> str:
    """One line for the owner."""
    if result.outcome == "merged":
        return f"{result.unit}: merged at {result.commit[:12]}"
    return f"{result.unit}: {result.outcome} ({result.reason})"


# ------------------------------------------------------------------- order


def merge_order(
    rows: Sequence[Unit], *, done: Collection[str], merged: Collection[str]
) -> list[str]:
    """The done, unmerged units in an order that merges producers first.

    A unit is listed once every unit it depends on is merged or listed
    before it; ties keep plan order. A unit waiting on a dependency that is
    neither merged nor done is left out.
    """
    ready = set(merged)
    pending = [row for row in rows if row.id in done and row.id not in ready]
    order: list[str] = []
    grew = True
    while grew:
        grew = False
        for row in pending:
            if row.id not in ready and all(need in ready for need in row.depends_on):
                order.append(row.id)
                ready.add(row.id)
                grew = True
    return order


# ------------------------------------------------------------ the approval


def _plan_problem(repo: Path, approval: Approval) -> str:
    """Why the plan file no longer gives the approved units; empty when it does."""
    plan = approval.units.plan
    try:
        raw = (repo / plan).read_bytes()
    except OSError as exc:
        return f"cannot read the plan {plan}: {exc.strerror}"
    if hashlib.sha256(raw).hexdigest() != approval.plan_sha:
        return f"the plan {plan} changed after it was approved"
    try:
        found, integrator, config_writes, policy = units.parse_plan_full(
            raw.decode(errors="replace")
        )
    except ValueError as exc:
        return str(exc)
    planned = units.Units(
        run=approval.units.run,
        plan=plan,
        plan_sha=approval.plan_sha,
        integrator_paths=integrator,
        units=found,
        run_policy=policy,
        integrator_config_writes=config_writes,
    )
    drift = units.diff_units(approval.units, planned)
    if drift:
        return f"the plan's units differ from the approved copy: {'; '.join(drift)}"
    return ""


def _approved(repo: Path, run_id: str) -> tuple[Approval, set[str]]:
    """The approval and the done units; raises when the plan is held."""
    state = units.plan_state(repo, run_id)
    if state.held or state.approval is None or state.units is None:
        held = state.held or "the plan is not approved."
        raise IntegrateError(f"Run {run_id}: {held} Nothing was merged.")
    problem = _plan_problem(repo, state.approval)
    if problem:
        raise IntegrateError(f"Run {run_id}: {problem}. Nothing was merged.")
    return state.approval, units.done_units(state.units, state.done)


# -------------------------------------------------------------------- git


def _git(ctx: _Context, *args: str) -> tuple[int, str]:
    done = ctx.git(["-C", str(ctx.tree), *args])
    return done.returncode, f"{done.stdout}{done.stderr}"


def _must(ctx: _Context, *args: str) -> str:
    """Stdout of a git command in the integrator worktree; raises on failure."""
    done = ctx.git(["-C", str(ctx.tree), *args])
    if done.returncode != 0:
        raise IntegrateError(
            f"git {' '.join(args)} failed in {ctx.tree}: {done.stderr.strip()}"
        )
    return done.stdout


def _on_branch(ctx: _Context, before: str) -> None:
    """Refuse unless the worktree is the integrator's and on its branch."""
    branch = integration_branch(ctx.run_id)
    top = ctx.git(["-C", str(ctx.tree), "rev-parse", "--show-toplevel"])
    if top.returncode != 0 or top.stdout.strip() != str(ctx.tree.resolve()):
        raise IntegrateError(
            f"{ctx.tree} is not the integrator's worktree; refusing to {before}."
        )
    head = ctx.git(["-C", str(ctx.tree), "symbolic-ref", "-q", "HEAD"])
    found = head.stdout.strip() if head.returncode == 0 else "a detached commit"
    if found != f"refs/heads/{branch}":
        raise IntegrateError(
            f"HEAD of {ctx.tree} is {found}, not {branch}; refusing to {before}."
        )


def _guard(ctx: _Context, before: str) -> None:
    """Refuse unless the worktree is the integrator's, on its branch, and has
    no tracked change (untracked files, such as build output, do not count)."""
    _on_branch(ctx, before)
    dirty = _must(ctx, "status", "--porcelain", "--untracked-files=no").strip()
    if dirty:
        raise IntegrateError(
            f"{ctx.tree} is not clean, so the integrator refuses to {before}:\n{dirty}"
        )


def _merged(ctx: _Context) -> set[str]:
    """Units with a ``merged`` entry whose commit is still on the branch."""
    found: set[str] = set()
    for entry in ledger.read(ctx.folder):
        unit, commit = entry.fields.get("unit"), entry.fields.get("commit")
        if entry.kind != MERGED or not isinstance(unit, str):
            continue
        if not isinstance(commit, str) or not commit:
            continue
        code, _ = _git(ctx, "merge-base", "--is-ancestor", commit, "HEAD")
        if code == 0:
            found.add(unit)
    return found


def _worktree(
    repo: Path, run_id: str, git: Runner, base_ref: str | None = None
) -> Path:
    """The integrator's worktree, made on the integration branch if missing."""
    try:
        integration = ensure_integration(repo, run_id, git, base_ref=base_ref)
    except IntegrationError as exc:
        raise IntegrateError(str(exc)) from exc
    tree = integrator_worktree(repo, run_id)
    if not tree.exists():
        exclude_worktrees(repo)
        made = git(["-C", str(repo), "worktree", "add", str(tree), integration.branch])
        if made.returncode != 0:
            raise IntegrateError(
                f"git worktree add {tree} failed: {made.stderr.strip()}"
            )
    return tree


@contextmanager
def integration_lock(
    folder: Path, run_id: str, *, fail_fast: bool = False
) -> Generator[None]:
    """One ``integrate`` per run at a time; a second one is refused."""
    folder.mkdir(mode=DIR_MODE, parents=True, exist_ok=True)
    fd = os.open(folder / LOCK_FILE, os.O_RDWR | os.O_CREAT, FILE_MODE)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            if fail_fast:
                raise
            raise IntegrateError(
                f"Another agent-ops integrate is running for run {run_id}."
            ) from exc
        yield
    finally:
        os.close(fd)


run_hold_folder = units.units_dir


def run_hold_revision(repo: Path, run_id: str) -> str | None:
    """Fingerprint the approved plan and its currently ready revisions."""
    try:
        approval, done = _approved(repo, run_id)
    except IntegrateError:
        return None
    if not done:
        return None
    git = make_runner("git")
    base = f"refs/heads/{integration_branch(run_id)}"
    tip = git(["-C", str(repo), "rev-parse", "--verify", base])
    refs = [f"refs/heads/{unit_branch(run_id, key)}" for key in done]
    pending = git(["-C", str(repo), "for-each-ref", f"--no-merged={base}", "--", *refs])
    if tip.returncode or pending.returncode or not pending.stdout.strip():
        return None
    return hashlib.sha256(
        (approval.plan_sha + approval.units_sha + tip.stdout + pending.stdout).encode()
    ).hexdigest()


# ------------------------------------------------------------------ checks


def default_checks(tree: Path) -> list[list[str]]:
    """The repo-level checks when none are given: ``agent-practice-sprawl check``
    when the tree has a ``agent-practice-sprawl.toml``, else none. Raises when it has one
    and Agent Practice Sprawl cannot be found."""
    if not modules.has_config(tree):
        return []
    command = modules.sprawl_command()
    if command is None:
        raise IntegrateError(
            "A Sprawl config exists but agent-practice-sprawl is not on PATH. "
            "Install Agent Practice Sprawl, or name the checks with --check."
        )
    return [[command, "check", "--no-update"]]


def _run_check(command: Sequence[str], cwd: Path, repo: Path) -> tuple[int, str]:
    """Exit code and combined output of one check."""
    from agent_ops import sprawl_approvals

    try:
        done = subprocess.run(
            list(command),
            cwd=cwd,
            env=sprawl_approvals.check_env(units.main_checkout(repo), cwd),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            errors="replace",
            timeout=CHECK_SECONDS,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        partial = exc.output if isinstance(exc.output, str) else ""
        return 124, f"{partial}\n(no result after {CHECK_SECONDS:.0f} s)"
    except OSError as exc:
        return 127, f"cannot run {list(command)!r}: {exc}"
    return done.returncode, done.stdout


# ------------------------------------------------------------------ merging


def _block(
    ctx: _Context,
    unit: Unit,
    reason: BlockReason,
    text: str,
    *,
    paths: Sequence[str] = (),
    **fields: object,
) -> MergeResult:
    """Mark a unit blocked and say why in the ledger."""
    _ = units.set_status(ctx.repo, ctx.run_id, unit.id, "blocked")
    ledger.append(
        ctx.folder,
        BLOCKED,
        ctx.now,
        unit=unit.id,
        reason=reason,
        text=text,
        paths=list(paths),
        **fields,
    )
    log_event("unit-blocked", run=ctx.run_id, unit=unit.id, reason=reason)
    return MergeResult(unit.id, "blocked", text, paths=tuple(paths))


def _outside(ctx: _Context, unit: Unit, commit: str) -> list[str]:
    """Paths the unit's commit changed, since it left the integration branch,
    that its unit may not change."""
    tip = _must(ctx, "rev-parse", "HEAD").strip()
    diff = _must(ctx, "diff", "--name-only", "--no-renames", "-z", f"{tip}...{commit}")
    integrator = ctx.approval.units.integrator_paths
    tree = unit_worktree(ctx.repo, ctx.run_id, unit.id)
    files = ctx.file_scopes[unit.id] if ctx.file_scopes is not None else None
    scope = files if files is not None else ctx.cfg
    guard = claims.config_guard_for(ctx.repo, unit.config_writes)
    return sorted(
        path
        for path in {name for name in diff.split("\0") if name}
        if guard.denies(path)
        or (
            not claims.scope_exempt(path, tree, ctx.report)
            and not claims.in_scope(path, unit, scope, integrator, False)
        )
    )


def _back_out(ctx: _Context, previous: str) -> None:
    """Put the integration branch back at ``previous``.

    Only the worktree and branch are checked first, not cleanliness: what a
    failed merge or check left behind is removed with ``git reset --hard``
    and ``git clean -fd`` (ignored files stay), in the integrator's own
    worktree only.
    """
    _on_branch(ctx, "reset")
    _ = _must(ctx, "reset", "-q", "--hard", previous)
    _ = _must(ctx, "clean", "-q", "-fd")


def _clean_untracked(ctx: _Context) -> None:
    """Remove untracked files the checks left (``git clean -fd``, never ``-x``),
    in the integrator's own worktree only."""
    _on_branch(ctx, "clean")
    _ = _must(ctx, "clean", "-q", "-fd")


def _changed_by_checks(ctx: _Context, merge: str) -> str:
    """What the checks changed in the worktree after the merge; empty if nothing."""
    branch = f"refs/heads/{integration_branch(ctx.run_id)}"
    head = ctx.git(["-C", str(ctx.tree), "symbolic-ref", "-q", "HEAD"])
    if head.returncode != 0 or head.stdout.strip() != branch:
        return "HEAD is no longer the integration branch"
    if _must(ctx, "rev-parse", "HEAD").strip() != merge:
        return "HEAD moved past the merge commit"
    dirty = _must(ctx, "status", "--porcelain", "--untracked-files=no").strip()
    return f"the worktree is not clean:\n{dirty}" if dirty else ""


def _commit_of(ctx: _Context, ref: str) -> str | None:
    done = ctx.git(
        ["-C", str(ctx.tree), "rev-parse", "--verify", "-q", f"{ref}^{{commit}}"]
    )
    found = done.stdout.strip()
    return found if done.returncode == 0 and found else None


def _failed(ctx: _Context, unit: Unit, reason: BlockReason, text: str) -> None:
    """Note a failed merge before backing it out. If the back-out cannot run
    (the worktree left its branch), the next run then knows the unit failed
    and blocks it, rather than treating it as interrupted."""
    ledger.append(
        ctx.folder, MERGE_FAILED, ctx.now, unit=unit.id, reason=reason, text=text
    )


def _refused(
    ctx: _Context, unit: Unit, previous: str, commit: str
) -> MergeResult | None:
    """Block a unit that changes paths outside its scope; keep a held one waiting."""
    from agent_ops import unit_scope

    try:
        unit_scope.check_content(ctx.repo, ctx.run_id, unit.id, commit)
    except claims.FileScopeError as exc:
        return _block(ctx, unit, "scope", str(exc))
    outside = _outside(ctx, unit, commit)
    if outside:
        files = ctx.file_scopes[unit.id] if ctx.file_scopes is not None else None
        scope = claims.scope_label(unit, files)
        text = f"changes outside unit {unit.id} ({scope}): {', '.join(outside)}"
        return _block(ctx, unit, "scope", text, paths=outside)
    keys = (ctx.run_id, unit_branch(ctx.run_id, unit.id))
    from agent_ops import merge_hold_gate

    held = merge_hold_gate.refusal(keys, str(ctx.repo), (previous, commit), ctx.git)
    return None if held is None else MergeResult(unit.id, "waiting", held.describe())


def _check_plan_unit(
    ctx: _Context,
    unit: Unit,
    merge: str,
    previous: str,
    plan_claims: tuple[PlanClaim, ...],
) -> MergeResult | None:
    if not plan_claims:
        return None
    from agent_ops import (
        briefs,
        config,
        divisions,
        divisions_match,
        merge_hold_gate,
        verification_gates,
    )

    mode = config.load_config().mode("plan-unit")
    decision = verification_gates.pre_merge_gate(
        ctx.repo, merge, plan_claims, mode=mode
    )
    if decision.verdict == "would-refuse":
        log_event(
            "plan-unit-would-refuse",
            run=ctx.run_id,
            unit=unit.id,
            receipt=decision.receipt_id,
            detail=decision.detail,
        )
        div = divisions_match.resolve_division(ctx.repo, divisions.load_divisions())
        _ = briefs.add_brief(
            briefs.BriefInput(
                div.name,
                f"plan-unit observe: {ctx.run_id}/{unit.id}",
                decision.detail,
                "info",
                ctx.repo.name,
                ctx.run_id,
            )
        )
        return None
    if decision.verdict == "refuse":
        _back_out(ctx, previous)
        hold = merge_hold_gate.add_hold(
            merge_hold_gate.new_hold(
                unit.id,
                "plan-unit",
                "lead",
                source="plan-unit",
                detail=decision.detail,
            )
        )
        return MergeResult(unit.id, "waiting", hold.describe())
    return None


def _check_merge_evidence(
    ctx: _Context, unit: Unit, previous: str, commit: str
) -> MergeResult | None:
    if ctx.git_override is not None:
        return None
    from agent_ops import verification_cli

    code, base_out = _git(ctx, "merge-base", previous, commit)
    base = base_out.strip() if code == 0 else previous
    ev = verification_cli.run_merge_evidence(
        verification_cli.EvidenceRequest(
            repo=ctx.repo,
            base=base,
            target=previous,
            candidate=commit,
            run_id=ctx.run_id,
            unit_id=unit.id,
        )
    )
    if ev.status in ("hold", "fail"):
        _failed(ctx, unit, "check", ev.detail)
        return _block(ctx, unit, "check", ev.detail)
    return None


def _check_final_sprawl(ctx: _Context, unit: Unit, merge: str, merged: set[str]) -> str:
    plan = ctx.approval.units
    policy = plan.run_policy
    if policy and (policy.backlog_paths or policy.backlog_cmd):
        return ""
    if not modules.has_config(ctx.tree) or any(
        row.id not in merged and row.id != unit.id and not is_read_only_mode(row.mode)
        for row in plan.units
    ):
        return ""
    command = modules.sprawl_command()
    if command is None:
        return "Final integration Sprawl check requires agent-practice-sprawl on PATH."
    code, output = _run_check(
        [command, "check", "--strict", "--no-update"], ctx.tree, ctx.repo
    )
    changed = _changed_by_checks(ctx, merge)
    if changed:
        return f"Final integration Sprawl check changed the worktree: {changed}"
    _clean_untracked(ctx)
    return (
        f"Final integration Sprawl check failed (exit {code}): {output[-OUTPUT_TAIL:]}"
        if code
        else ""
    )


def _hold_final_sprawl(
    ctx: _Context, unit: Unit, merge: str, previous: str, merged: set[str]
) -> MergeResult | None:
    detail = _check_final_sprawl(ctx, unit, merge, merged)
    if not detail:
        return None
    from agent_ops import merge_hold_gate

    hold = merge_hold_gate.add_hold(
        merge_hold_gate.new_hold(
            ctx.run_id,
            "sprawl",
            "lead",
            source=f"integration:{merge}:{time.time_ns()}",
            detail=detail,
        )
    )
    _on_branch(ctx, "back out the final Sprawl check")
    ref = f"refs/heads/{integration_branch(ctx.run_id)}"
    code, _ = _git(ctx, "update-ref", ref, previous, merge)
    if code != 0:
        raise IntegrateError(f"Integration tip moved during Sprawl. {hold.describe()}")
    _ = _must(
        ctx, "restore", "--source", previous, "--staged", "--worktree", "--", ":/"
    )
    _clean_untracked(ctx)
    ledger.append(
        ctx.folder,
        INTERRUPTED,
        ctx.now,
        unit=unit.id,
        reset_to=previous,
        check_commit=merge,
        hold=hold.id,
    )
    return MergeResult(unit.id, "waiting", hold.describe())


def _validate_merge(
    ctx: _Context, unit: Unit, merge: str, previous: str
) -> MergeResult | None:
    from agent_ops import unit_scope

    try:
        unit_scope.check_content(ctx.repo, ctx.run_id, unit.id, merge)
    except claims.FileScopeError as exc:
        _back_out(ctx, previous)
        return _block(ctx, unit, "scope", str(exc))
    for command in (unit.check, *ctx.checks):
        code, output = _run_check(command, ctx.tree, ctx.repo)
        if code != 0:
            text = f"check failed with exit {code}: {' '.join(command)}"
            _failed(ctx, unit, "check", text)
            _back_out(ctx, previous)
            return _block(
                ctx,
                unit,
                "check",
                text,
                check=list(command),
                output=output[-OUTPUT_TAIL:],
            )
    return None


def _merge_one(ctx: _Context, unit: Unit, merged: set[str]) -> MergeResult:
    branch = f"refs/heads/{unit_branch(ctx.run_id, unit.id)}"
    _guard(ctx, "merge")
    previous = _must(ctx, "rev-parse", "HEAD").strip()
    # One commit for the scope check, the merge and the record, so a worker
    # committing to its branch meanwhile changes nothing that is merged.
    commit = _commit_of(ctx, branch)
    if commit is None:
        return _block(ctx, unit, "branch", f"its branch {branch} does not exist")
    refused = _refused(ctx, unit, previous, commit) or _check_merge_evidence(
        ctx, unit, previous, commit
    )
    if refused is not None:
        return refused
    ledger.append(
        ctx.folder,
        MERGING,
        ctx.now,
        unit=unit.id,
        previous=previous,
        branch_commit=commit,
    )
    subject = f"agent-ops: merge unit {unit.id}"[:72]
    message = f"{subject}\n\nUnit: {unit.id}\nRun: {ctx.run_id}"
    result, hooks = merge_commit(
        str(ctx.tree), "-m", message, commit, git=ctx.git_override
    )
    if result.returncode != 0:
        failure = merge_failure(ctx.git, str(ctx.tree), result, hooks)
        output = f"{result.stdout}{result.stderr}"
        _failed(ctx, unit, failure.kind, failure.detail)
        _ = _git(ctx, "merge", "--abort")
        _back_out(ctx, previous)
        return _block(
            ctx,
            unit,
            failure.kind,
            failure.detail,
            paths=failure.paths,
            output=output[-OUTPUT_TAIL:],
        )
    merge = _must(ctx, "rev-parse", "HEAD").strip()
    if problem := _validate_merge(ctx, unit, merge, previous):
        return problem
    from agent_ops import verification_gates

    plan_claims = (
        (verification_gates.PlanClaim(ctx.approval.units.plan, (unit.id,)),)
        if ctx.approval.units.plan
        else ()
    )
    changed = _changed_by_checks(ctx, merge)
    if changed:
        text = f"a check changed the worktree: {changed}"
        _failed(ctx, unit, "check", text)
        _back_out(ctx, previous)
        blocked: MergeResult | None = _block(ctx, unit, "check", text)
    else:
        _clean_untracked(ctx)
        blocked = _check_plan_unit(ctx, unit, merge, previous, plan_claims) or (
            _hold_final_sprawl(ctx, unit, merge, previous, merged)
        )
    if blocked is not None:
        return blocked
    ledger.append(
        ctx.folder,
        MERGED,
        ctx.now,
        unit=unit.id,
        branch=branch,
        branch_commit=commit,
        commit=merge,
        previous=previous,
    )
    if plan_claims:
        _ = verification_gates.record_landed_links(
            ctx.repo, merge, plan_claims, ctx.run_id, "integrator"
        )
    log_event("unit-merged", run=ctx.run_id, unit=unit.id, commit=merge)
    return MergeResult(unit.id, "merged", commit=merge)


def unresolved_merges(
    entries: Sequence[ledger.Entry],
) -> list[tuple[ledger.Entry, ledger.Entry | None]]:
    """Merges an earlier run started and never finished: each ``merging``
    entry with no later ``merged``, ``blocked`` or ``interrupted`` entry for
    its unit, with the ``merge-failed`` entry written after it, if any."""
    open_: dict[str, tuple[ledger.Entry, ledger.Entry | None]] = {}
    for entry in entries:
        unit = entry.fields.get("unit")
        if not isinstance(unit, str):
            continue
        if entry.kind == MERGING:
            open_[unit] = (entry, None)
        elif entry.kind == MERGE_FAILED and unit in open_:
            open_[unit] = (open_[unit][0], entry)
        elif entry.kind in (MERGED, BLOCKED, INTERRUPTED):
            _ = open_.pop(unit, None)
    return list(open_.values())


def _recover(ctx: _Context) -> list[MergeResult]:
    """Back out merges an earlier run left unfinished.

    When the tip is still that merge (its parents are the recorded previous
    tip and unit commit) or the previous tip itself, the branch is put back
    at the previous tip. A merge whose failure was recorded then blocks its
    unit, as it would have. One with no failure recorded was interrupted,
    for instance by a killed shell: no fault of the unit, which stays done
    and goes back in the merge queue (an ``interrupted`` entry). When the
    tip moved on, nothing is reset and the unit is blocked for the owner.

    The worktree must be on the integration branch first, or nothing is
    resolved: an entry is resolved only by a decision made on that branch.
    The tip is read from the branch ref, never from HEAD.
    """
    pending = unresolved_merges(ledger.read(ctx.folder))
    if not pending:
        return []
    _on_branch(ctx, "recover an interrupted merge")
    ref = f"refs/heads/{integration_branch(ctx.run_id)}"
    rows = {row.id: row for row in ctx.approval.units.units}
    results: list[MergeResult] = []
    for entry, failure in pending:
        unit = rows.get(str(entry.fields.get("unit")))
        previous, commit = (
            entry.fields.get("previous"),
            entry.fields.get("branch_commit"),
        )
        if unit is None or not isinstance(previous, str) or not isinstance(commit, str):
            continue
        tip = _must(ctx, "rev-parse", ref).strip()
        parents = _git(ctx, "rev-parse", f"{ref}^1", f"{ref}^2")
        ours = parents[0] == 0 and parents[1].split() == [previous, commit]
        log_event("merge-interrupted", run=ctx.run_id, unit=unit.id, tip=tip)
        if not (ours or tip == previous):
            text = (
                "an earlier integrate stopped while merging it; the tip moved "
                "on, so nothing was reset"
            )
            results.append(_block(ctx, unit, "interrupted", text))
            continue
        _ = _git(ctx, "merge", "--abort")  # a merge left half done, if any
        _back_out(ctx, previous)
        if failure is None:
            ledger.append(
                ctx.folder, INTERRUPTED, ctx.now, unit=unit.id, reset_to=previous
            )
            continue
        why = failure.fields.get("text")
        text = (
            f"an earlier integrate stopped while backing it out after: {why}; "
            f"reset to {previous[:12]}"
        )
        results.append(_block(ctx, unit, "interrupted", text))
    return results


def _report(run_id: str) -> str:
    found = load_run(run_id)
    return found.report if found is not None else ""


def _needs(unit: Unit, merged: Collection[str]) -> str:
    return f"needs {', '.join(d for d in unit.depends_on if d not in merged)}"


def _merge_ready(
    ctx: _Context,
    order: Sequence[str],
    rows: Mapping[str, Unit],
    merged: set[str],
    keep_going: bool,
) -> list[MergeResult]:
    """Merge the units in ``order``, adding each merged id to ``merged``.

    A unit whose needs are not merged waits. After a failure every later
    unit waits, unless ``keep_going``.
    """
    results: list[MergeResult] = []
    stopped = False
    for ident in order:
        unit = rows[ident]
        if stopped:
            results.append(MergeResult(ident, "waiting", STOPPED))
        elif not all(need in merged for need in unit.depends_on):
            results.append(MergeResult(ident, "waiting", _needs(unit, merged)))
        else:
            result = _merge_one(ctx, unit, merged)
            results.append(result)
            if result.outcome == "merged":
                merged.add(ident)
            elif result.outcome == "blocked":
                stopped = not keep_going
    return results


def _queue_file_scopes(
    repo: Path, run_id: str, folder: Path, approval: Approval
) -> Mapping[str, frozenset[str]] | None:
    if ledger.external_units(ledger.read(folder)):
        raise IntegrateError(
            f"Run {run_id} uses external landings. Reconcile on the target branch."
        )
    try:
        return claims.file_scopes(repo, run_id, approval)
    except claims.FileScopeError as exc:
        raise IntegrateError(f"Run {run_id}: invalid named-file scope. {exc}") from exc


def integrate(
    repo: Path,
    run_id: str,
    check: Sequence[Sequence[str]] | None = None,
    *,
    keep_going: bool = False,
    now: float | None = None,
    git: Runner | None = None,
    base_ref: str | None = None,
) -> list[MergeResult]:
    """Merge every unit that is ready, in merge order; one result per unit
    that is done and not merged, merged ones first.

    ``check`` is the repo-level checks run after each unit's own check;
    None means ``default_checks``. Raises ``IntegrateError`` when it refuses
    to run, or when the worktree is not safe to merge into or reset.
    """
    runner = make_runner("git") if git is None else git
    approval, done = _approved(repo, run_id)
    folder = units.units_dir(repo, run_id)
    if folder is None:
        raise IntegrateError(f"{repo} is not a git repo.")
    with integration_lock(folder, run_id):
        file_scopes = _queue_file_scopes(repo, run_id, folder, approval)
        tree = _worktree(repo, run_id, runner, base_ref=base_ref)
        cfg = modules.load_modules(tree) if file_scopes is None else None
        if cfg is not None and not cfg.available:
            raise IntegrateError(
                f"Cannot tell which module a path is in: {cfg.reason}. The "
                "integrator does not merge without its scope check."
            )
        ctx = _Context(
            repo=repo,
            run_id=run_id,
            tree=tree,
            folder=folder,
            approval=approval,
            cfg=cfg,
            file_scopes=file_scopes,
            checks=default_checks(tree) if check is None else check,
            git=runner,
            git_override=git,
            now=time.time() if now is None else now,
            report=_report(run_id),
        )
        results = _recover(ctx)
        done -= {result.unit for result in results}
        merged = _merged(ctx)
        rows = {row.id: row for row in approval.units.units}
        order = merge_order(approval.units.units, done=done, merged=merged)
        results.extend(_merge_ready(ctx, order, rows, merged, keep_going))
        results.extend(
            MergeResult(row.id, "waiting", _needs(row, merged))
            for row in approval.units.units
            if row.id in done and row.id not in merged and row.id not in order
        )
    return results

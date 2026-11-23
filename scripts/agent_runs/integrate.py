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
Before every merge and every reset, ``HEAD`` must be that branch and the
worktree clean, or nothing is done. For each unit:

1. The diff of its branch since it left the integration branch may touch
   only its modules and their tests, and no integrator path. ``growth.toml``
   must be usable to tell, or nothing is merged.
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

from agent_runs import claims, ledger, modules, units
from agent_runs.commands import make_runner
from agent_runs.integration import (
    IntegrationError,
    ensure_integration,
    integration_branch,
)
from agent_runs.runs import DIR_MODE, FILE_MODE, log_event
from agent_runs.spawn import unit_branch

if TYPE_CHECKING:
    from collections.abc import Collection, Generator, Sequence
    from pathlib import Path

    from agent_runs.commands import Runner
    from agent_runs.units import Approval, Unit

type Outcome = Literal["merged", "blocked", "waiting"]
type BlockReason = Literal["scope", "conflict", "check", "branch"]

MERGED = "merged"
BLOCKED = "blocked"
OUTPUT_TAIL = 4000  # characters of failing output kept in the ledger
CHECK_SECONDS = 3600.0
LOCK_FILE = "integrate.lock"
GROWTH_CHECK = "growth-check"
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
    paths: tuple[str, ...] = ()  # out-of-scope or conflicted paths


@dataclass(frozen=True)
class _Context:
    """What every merge of one ``integrate`` call needs."""

    repo: Path
    run_id: str
    tree: Path
    folder: Path
    approval: Approval
    cfg: modules.ModuleMap
    checks: Sequence[Sequence[str]]
    git: Runner
    now: float


def integrator_worktree(repo: Path, run_id: str) -> Path:
    return repo / ".worktrees" / f"run-{run_id}-integration"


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
        found, integrator = units.parse_plan(raw.decode(errors="replace"))
    except ValueError as exc:
        return str(exc)
    planned = units.Units(
        run=approval.units.run,
        plan=plan,
        plan_sha=approval.plan_sha,
        integrator_paths=integrator,
        units=found,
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


def _guard(ctx: _Context, before: str) -> None:
    """Refuse unless the worktree is the integrator's, on its branch, and clean."""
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
    dirty = _must(ctx, "status", "--porcelain").strip()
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


def _worktree(repo: Path, run_id: str, git: Runner) -> Path:
    """The integrator's worktree, made on the integration branch if missing."""
    try:
        integration = ensure_integration(repo, run_id, git)
    except IntegrationError as exc:
        raise IntegrateError(str(exc)) from exc
    tree = integrator_worktree(repo, run_id)
    if not tree.exists():
        made = git(["-C", str(repo), "worktree", "add", str(tree), integration.branch])
        if made.returncode != 0:
            raise IntegrateError(
                f"git worktree add {tree} failed: {made.stderr.strip()}"
            )
    return tree


@contextmanager
def _exclusive(folder: Path, run_id: str) -> Generator[None]:
    """One ``integrate`` per run at a time; a second one is refused."""
    folder.mkdir(mode=DIR_MODE, parents=True, exist_ok=True)
    fd = os.open(folder / LOCK_FILE, os.O_RDWR | os.O_CREAT, FILE_MODE)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise IntegrateError(
                f"Another agent-runs integrate is running for run {run_id}."
            ) from exc
        yield
    finally:
        os.close(fd)


# ------------------------------------------------------------------ checks


def default_checks(tree: Path) -> list[list[str]]:
    """The repo-level checks when none are given: ``growth-check check``
    when the tree has a ``growth.toml``, else none. Raises when it has one
    and growth-check cannot be found."""
    if not (tree / modules.GROWTH_TOML).is_file():
        return []
    scripts = modules.growth_check_scripts()
    found = scripts / GROWTH_CHECK if scripts is not None else None
    if found is None or not found.is_file():
        raise IntegrateError(
            "growth.toml exists but growth-check was not found next to "
            f"agent-runs (or through {modules.ENV_SCRIPTS}). Install the "
            "growth-checks plugin, or name the checks with --check."
        )
    return [[str(found), "check", "--no-update"]]


def _run_check(command: Sequence[str], cwd: Path) -> tuple[int, str]:
    """Exit code and combined output of one check."""
    try:
        done = subprocess.run(
            list(command),
            cwd=cwd,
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


def _outside(ctx: _Context, unit: Unit, branch: str) -> list[str]:
    """Paths the unit's branch changed that its unit may not change."""
    tip = _must(ctx, "rev-parse", "HEAD").strip()
    diff = _must(ctx, "diff", "--name-only", "--no-renames", "-z", f"{tip}...{branch}")
    integrator = ctx.approval.units.integrator_paths
    return sorted(
        path
        for path in {name for name in diff.split("\0") if name}
        if not claims.in_scope(path, unit, ctx.cfg, integrator, False)
    )


def _back_out(ctx: _Context, previous: str) -> None:
    _guard(ctx, "reset")
    _ = _must(ctx, "reset", "-q", "--hard", previous)


def _merge_one(ctx: _Context, unit: Unit) -> MergeResult:
    branch = f"refs/heads/{unit_branch(ctx.run_id, unit.id)}"
    _guard(ctx, "merge")
    previous = _must(ctx, "rev-parse", "HEAD").strip()
    code, _ = _git(ctx, "rev-parse", "--verify", "-q", branch)
    if code != 0:
        return _block(ctx, unit, "branch", f"its branch {branch} does not exist")
    outside = _outside(ctx, unit, branch)
    if outside:
        text = (
            f"changes outside unit {unit.id} (modules: {', '.join(unit.modules)}): "
            f"{', '.join(outside)}"
        )
        return _block(ctx, unit, "scope", text, paths=outside)
    message = f"agent-runs: merge unit {unit.id} of run {ctx.run_id}"
    code, output = _git(ctx, "merge", "--no-ff", "--no-edit", "-m", message, branch)
    if code != 0:
        unmerged = ["diff", "--name-only", "-z", "--diff-filter=U"]
        listed = ctx.git(["-C", str(ctx.tree), *unmerged]).stdout
        conflicted = sorted({name for name in listed.split("\0") if name})
        _ = _git(ctx, "merge", "--abort")
        _guard(ctx, "go on after the failed merge")
        if _must(ctx, "rev-parse", "HEAD").strip() != previous:
            raise IntegrateError(f"HEAD of {ctx.tree} moved during a failed merge.")
        text = f"the merge failed (conflict in {', '.join(conflicted) or 'the tree'})"
        return _block(
            ctx, unit, "conflict", text, paths=conflicted, output=output[-OUTPUT_TAIL:]
        )
    for command in (unit.check, *ctx.checks):
        code, output = _run_check(command, ctx.tree)
        if code != 0:
            text = f"check failed with exit {code}: {' '.join(command)}"
            result = _block(
                ctx,
                unit,
                "check",
                text,
                check=list(command),
                output=output[-OUTPUT_TAIL:],
            )
            _back_out(ctx, previous)
            return result
    commit = _must(ctx, "rev-parse", "HEAD").strip()
    ledger.append(
        ctx.folder,
        MERGED,
        ctx.now,
        unit=unit.id,
        branch=branch,
        commit=commit,
        previous=previous,
    )
    log_event("unit-merged", run=ctx.run_id, unit=unit.id, commit=commit)
    return MergeResult(unit.id, "merged", commit=commit)


def _needs(unit: Unit, merged: Collection[str]) -> str:
    return f"needs {', '.join(d for d in unit.depends_on if d not in merged)}"


def integrate(
    repo: Path,
    run_id: str,
    check: Sequence[Sequence[str]] | None = None,
    *,
    keep_going: bool = False,
    now: float | None = None,
    git: Runner | None = None,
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
    with _exclusive(folder, run_id):
        tree = _worktree(repo, run_id, runner)
        cfg = modules.load_modules(tree)
        if not cfg.available:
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
            checks=default_checks(tree) if check is None else check,
            git=runner,
            now=time.time() if now is None else now,
        )
        merged = _merged(ctx)
        rows = {row.id: row for row in approval.units.units}
        order = merge_order(approval.units.units, done=done, merged=merged)
        results: list[MergeResult] = []
        stopped = False
        for ident in order:
            unit = rows[ident]
            if stopped:
                results.append(MergeResult(ident, "waiting", STOPPED))
            elif not all(need in merged for need in unit.depends_on):
                results.append(MergeResult(ident, "waiting", _needs(unit, merged)))
            else:
                result = _merge_one(ctx, unit)
                results.append(result)
                if result.outcome == "merged":
                    merged.add(ident)
                else:
                    stopped = not keep_going
        results.extend(
            MergeResult(row.id, "waiting", _needs(row, merged))
            for row in approval.units.units
            if row.id in done and row.id not in merged and row.id not in order
        )
    return results

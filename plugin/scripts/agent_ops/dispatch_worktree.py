"""Git worktree isolation for ``dispatch --mode build`` and deterministic merge."""

from __future__ import annotations

import time
from dataclasses import replace
from pathlib import Path
from typing import TypedDict, Unpack

from agent_ops import dispatch_worktree_batch_recovery as _recovery
from agent_ops import dispatch_worktree_gate as _gate
from agent_ops import dispatch_worktree_integration as _integration
from agent_ops import dispatch_worktree_merge as _merge
from agent_ops import dispatch_worktree_plan as _plan
from agent_ops import dispatch_worktree_run as _run
from agent_ops import dispatch_worktree_store as _store
from agent_ops import folder_trust as _trust
from agent_ops import verification_batch as _batch
from agent_ops.commands import Runner, make_runner
from agent_ops.dispatch_conflicts import scan_conflicts as scan_conflicts
from agent_ops.dispatch_worktree_readiness import hold_revision as hold_revision
from agent_ops.division_pause import paused as paused_divisions

DispatchWorktree = _store.DispatchWorktree
IntegrateOutcome = _store.IntegrateOutcome
IntegrateResult = _store.IntegrateResult
WorktreeStatus = _store.WorktreeStatus
dispatch_lock = _store.dispatch_lock
require_launch_state = _store.require_launch_state
report_unreadable = _store.report_unreadable
records_problem = _store.records_problem
integrate_dispatch = _merge.integrate_dispatch
integration_branch = _merge.integration_branch
load_worktrees = _store.load_worktrees
merge_hold_refusal = _gate.merge_hold_refusal
pipeline_hold = _merge.pipeline_hold
pipeline_hold_refusal = _gate.pipeline_hold_refusal
preapprove_folder_trust = _trust.preapprove_folder_trust
upsert_record = _store.upsert_record
plan_link_pairs = _plan.plan_link_pairs
worker_reports = _store.worker_reports
finish_records = _store.finish_records
register_completed_run = _run.register_completed_run
deliver_recovery = _recovery.deliver_recovery

_WORKTREES_DIR = ".worktrees"
type BuildSource = Path | tuple[Path, str]


def _source(source: BuildSource) -> tuple[Path, str]:
    return source if isinstance(source, tuple) else (source, "")


def pending_batch_dispatch_ids(repo: Path, git: Runner) -> frozenset[str] | None:
    """Dispatch IDs pending in the repo's ``master`` batch; None when unknown."""
    batch = _batch.tracked_batch(repo, "master", git)
    if batch is None:
        return None
    path = batch.folder / "ledger.jsonl"
    try:
        before = path.read_text(encoding="utf-8") if path.exists() else ""
        parsed = len(batch.entries())
        ids = frozenset(member.dispatch for member in batch.pending())
        after = path.read_text(encoding="utf-8") if path.exists() else ""
    except (OSError, UnicodeError, ValueError):
        return None
    lines = sum(1 for line in before.splitlines() if line.strip())
    return ids if before == after and lines == parsed else None


def integrate_completed(
    *,
    herdr: Runner | None = None,
    git: Runner | None = None,
    state_dir: Path | None = None,
) -> list[IntegrateResult]:
    """Integrate all finished active build-dispatch worktrees."""
    if git is None and state_dir is None:
        _run.register_ready_runs(time.time())
    held, rows = paused_divisions(), load_worktrees(state_dir)
    eligible = [r for r in rows if r.division not in held]
    if not eligible:
        return []
    statuses = _store.live_agent_statuses(
        make_runner("herdr") if herdr is None else herdr
    )
    if statuses is None:
        return []
    return _integration.integrate_pass(eligible, statuses, git, state_dir)


def _ensure_excluded(repo: Path, git_run: Runner) -> None:
    done = git_run(["-C", str(repo), "rev-parse", "--git-common-dir"])
    raw = done.stdout.strip()
    if done.returncode != 0 or not raw:
        return
    exclude_path = (repo / raw).resolve() / "info" / "exclude"
    text = exclude_path.read_text(encoding="utf-8") if exclude_path.is_file() else ""
    listed = {line.strip().lstrip("/").rstrip("/") for line in text.splitlines()}
    if _WORKTREES_DIR in listed:
        return
    exclude_path.parent.mkdir(parents=True, exist_ok=True)
    gap = "\n" if text and not text.endswith("\n") else ""
    with exclude_path.open("a", encoding="utf-8") as handle:
        _ = handle.write(f"{gap}{_WORKTREES_DIR}/\n")


def prepare_build_worktree(
    scope: BuildSource,
    dispatch_id: str,
    division: str,
    agent: str,
    *,
    state_dir: Path | None = None,
) -> DispatchWorktree | None:
    """Create and record an isolated git worktree for ``dispatch --mode build``."""
    from agent_ops import merge_holds

    merge_holds.require_pickup(dispatch_id)
    scope, requested_base = _source(scope)
    git_run = make_runner("git")
    root = git_run(["-C", str(scope), "rev-parse", "--show-toplevel"])
    if root.returncode != 0 or not (root_path := root.stdout.removesuffix("\n")):
        if requested_base:
            raise ValueError("could not find the repository for the verified design")
        return None
    repo = Path(root_path)
    target = requested_base or "HEAD"
    head = git_run(["-C", str(repo), "rev-parse", "--verify", "-q", target])
    if head.returncode != 0 or not (base_commit := head.stdout.strip()):
        if requested_base:
            raise ValueError("could not resolve the pinned design build base")
        return None
    _ensure_excluded(repo, git_run)
    worktree = repo / _WORKTREES_DIR / f"dispatch-{dispatch_id}"
    branch = f"dispatch/{dispatch_id}"
    added = git_run(
        ["-C", str(repo), "worktree", "add", "-b", branch, str(worktree), base_commit]
    )
    if added.returncode != 0:
        raise ValueError(
            f"git worktree add failed for {repo.name}: {added.stderr.strip()}"
        )
    record = DispatchWorktree(
        dispatch_id,
        division,
        str(repo),
        str(worktree),
        branch,
        base_commit,
        agent,
        time.time(),
    )
    _store.upsert_record(record, state_dir)
    return record


def for_mode(
    mode: str, repo: BuildSource, dispatch_id: str, division: str, agent: str
) -> DispatchWorktree | None:
    """Prepare a build worktree when ``mode == 'build'``, else return None."""
    if mode != "build":
        return None
    return prepare_build_worktree(repo, dispatch_id, division, agent)


class _GoalFields(TypedDict, total=False):
    scope: str
    design: str
    plan_links: tuple[tuple[str, str], ...]
    write_paths: tuple[str, ...]


def record_goal(
    wt: DispatchWorktree | None,
    task: str,
    **fields: Unpack[_GoalFields],
) -> DispatchWorktree | None:
    """Store the dashboard goal and the build ``--scope``, ``--design``, or plan links."""
    if unknown := fields.keys() - _GoalFields.__annotations__.keys():
        raise TypeError(f"Unexpected goal fields: {sorted(unknown)}")
    if wt is None:
        return None
    scope, design = fields.get("scope", ""), fields.get("design", "")
    plan_links, write_paths = (
        fields.get("plan_links", ()),
        fields.get("write_paths", ()),
    )
    goal = _store.goal_text(task) or wt.goal
    if (goal, scope, design, plan_links, write_paths) == (
        wt.goal,
        wt.scope,
        wt.design,
        wt.plan_links,
        wt.write_paths,
    ):
        return wt
    wt = replace(
        wt,
        goal=goal,
        scope=scope,
        design=design,
        plan_links=plan_links,
        write_paths=write_paths,
    )
    _store.upsert_record(wt)
    return wt


def worktree_env(wt: DispatchWorktree | None) -> tuple[tuple[str, str], ...]:
    """Return worker environment pairs for an isolated build worktree."""
    if wt is None:
        return ()
    return (
        ("AGENT_OPS_WORKTREE", wt.worktree),
        ("AGENT_OPS_BRANCH", wt.branch),
        ("AGENT_OPS_MAIN_REPO", wt.repo),
    )


_CPU_WAIT = " Before running heavy build, test, or `just ci` commands when parallel builds may be active, run `wait-for-cpu` (if installed on PATH)."


def build_note(wt: DispatchWorktree | None) -> str:
    """Render build-mode verification and commit instructions for a worker."""
    if wt is None:
        return f"{_CPU_WAIT} Verify changes with `just check` (or repo tests) before finishing."
    claims = " ".join(f"--plan {plan} --unit {unit}" for plan, unit in wt.plan_links)
    return (
        f" Work in isolated worktree {wt.worktree} on branch `{wt.branch}`.{_CPU_WAIT}"
        f" Commit cleanly, then run `agent-ops verify --base {wt.base_commit} --candidate HEAD --run`."
        " Follow the selected recipe, including `just ci` for full verification. Record tier, base, candidate, commands and result."
        f" Preserve these claimed plan units in the gate brief: {claims or 'none'}. A missing or partial unit holds landing."
        " Deterministic integration merges into the integration branch and removes the worktree."
        " File any `decision` briefs before the final `info` gate brief."
        " When checks pass and the commit is ready, file a manual `info` brief titled `gate: pass ...`."
        " That brief must include a line `commit: <full SHA>` for the branch tip. A missing SHA, or any other SHA, stays unmerged."
        " An open `decision` or `blocker` brief holds integration. If verification fails, file a `blocker` brief titled `gate: fail ...`."
    )

"""Git worktree isolation for ``dispatch --mode build`` and deterministic merge."""

from __future__ import annotations

import time
from dataclasses import replace
from pathlib import Path

from agent_ops import dispatch_worktree_gate as _gate
from agent_ops import dispatch_worktree_merge as _merge
from agent_ops import dispatch_worktree_store as _store
from agent_ops import folder_trust as _trust
from agent_ops.commands import Runner, make_runner
from agent_ops.dispatch_worktree_readiness import hold_revision as hold_revision
from agent_ops.division_pause import paused as paused_divisions

DispatchWorktree = _store.DispatchWorktree
IntegrateOutcome = _store.IntegrateOutcome
IntegrateResult = _store.IntegrateResult
WorktreeStatus = _store.WorktreeStatus
dispatch_lock = _store.dispatch_lock
integrate_dispatch = _merge.integrate_dispatch
integration_branch = _merge.integration_branch
load_worktrees = _store.load_worktrees
merge_hold_refusal = _merge.merge_hold_refusal
pipeline_hold = _merge.pipeline_hold
pipeline_hold_refusal = _merge.pipeline_hold_refusal
preapprove_folder_trust = _trust.preapprove_folder_trust
upsert_record = _store.upsert_record
worker_reports = _store.worker_reports
finish_records = _store.finish_records

_WORKTREES_DIR = ".worktrees"
type BuildSource = Path | tuple[Path, str]


def _source(source: BuildSource) -> tuple[Path, str]:
    return source if isinstance(source, tuple) else (source, "")


def integrate_completed(
    *,
    herdr: Runner | None = None,
    git: Runner | None = None,
    state_dir: Path | None = None,
) -> list[IntegrateResult]:
    """Integrate all finished active build-dispatch worktrees."""
    held, rows = paused_divisions(), load_worktrees(state_dir)
    active = [r for r in rows if r.status == "active" and r.division not in held]
    if not active:
        return []
    statuses = _store.live_agent_statuses(
        make_runner("herdr") if herdr is None else herdr
    )
    if statuses is None:
        return []
    return [
        integrate_dispatch(rec, git=git, state_dir=state_dir, agent_statuses=statuses)
        for rec in active
    ]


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


def record_goal(wt: DispatchWorktree | None, task: str) -> DispatchWorktree | None:
    """Store the task's first sentence as the worktree's dashboard goal."""
    if wt is None or not (goal := _store.goal_text(task)):
        return wt
    wt = replace(wt, goal=goal)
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
    return (
        f" Work in isolated worktree {wt.worktree} on branch `{wt.branch}`.{_CPU_WAIT}"
        " Run `just ci` (or repo tests if absent) and commit cleanly on this branch."
        " Deterministic integration merges into the integration branch and removes the worktree."
        " File any `decision` briefs before the final `info` gate brief."
        " When checks pass and the commit is ready, file a manual `info` brief titled `gate: pass ...`."
        " That brief must include a line `commit: <full SHA>` for the branch tip. A missing SHA, or any other SHA, stays unmerged."
        " An open `decision` or `blocker` brief holds integration. If verification fails, file a `blocker` brief titled `gate: fail ...`."
    )


_CONFLICT_WINDOW_S = 72 * 3600


def scan_conflicts(
    state_dir: Path | None = None,
    *,
    now: float | None = None,
    git: Runner | None = None,
) -> list[str]:
    """Return garden findings for unresolved build-dispatch merge conflicts."""
    git_run = make_runner("git") if git is None else git
    conflicts = _gate.unresolved_conflicts(state_dir, git_run)
    cutoff = (time.time() if now is None else now) - _CONFLICT_WINDOW_S
    older = [r for r in conflicts if r.created_at < cutoff]
    findings = [
        f"dispatch-worktree: conflict in {Path(r.repo).name or r.repo} ({r.branch}: {', '.join(r.conflict_files) or 'unknown'})"
        for r in conflicts
        if r.created_at >= cutoff
    ]
    if older:
        oldest = min(older, key=lambda r: (r.created_at, r.dispatch_id)).dispatch_id
        repos = len({r.repo for r in older})
        findings.append(
            f"dispatch-worktree: {len(older)} conflict record(s) older than 3d in {repos} repo(s), oldest {oldest}; see agent-ops cleanup"
        )
    return findings

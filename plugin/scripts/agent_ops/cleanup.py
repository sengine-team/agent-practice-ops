"""Bounded deterministic cleanup for Agent Ops state, tmp, worktrees, and host logs."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from agent_ops import (
    cleanup_sessions,
    cleanup_state,
    cleanup_tmp,
    cleanup_worktrees,
    dispatch_worktree,
    host_config,
    paths,
)
from agent_ops.commands import Runner, make_runner

clean_dead_tmp = cleanup_tmp.clean_dead_tmp
clean_host_sessions = cleanup_sessions.clean_host_sessions
reap_dispatch_worktrees = cleanup_worktrees.reap_dispatch_worktrees


@dataclass(frozen=True)
class CleanupOptions:
    """Switches for one bounded cleanup pass."""

    dry_run: bool = True
    apply: bool = False
    host_sessions: bool | None = None
    state_dir: Path | None = None
    host: host_config.HostConfig | None = None
    git: Runner | None = None


@dataclass(frozen=True)
class CleanupResult:
    """Counts from one cleanup pass."""

    dry_run: bool
    state_removed: int = 0
    tmp_removed: int = 0
    worktrees_reaped: tuple[str, ...] = ()
    worktrees_refused: tuple[str, ...] = ()
    host_sessions_removed: int = 0

    def summary_line(self) -> str:
        tag = "cleanup (dry-run)" if self.dry_run else "cleanup"
        return (
            f"{tag}: state {self.state_removed} removed; "
            f"tmp {self.tmp_removed} removed; "
            f"worktrees {len(self.worktrees_reaped)} reaped / "
            f"{len(self.worktrees_refused)} refused; "
            f"host sessions {self.host_sessions_removed} removed"
        )

    def to_dict(self) -> dict[str, object]:
        return {
            "dry_run": self.dry_run,
            "state_removed": self.state_removed,
            "tmp_removed": self.tmp_removed,
            "worktrees_reaped": list(self.worktrees_reaped),
            "worktrees_refused": list(self.worktrees_refused),
            "host_sessions_removed": self.host_sessions_removed,
        }


def _active_ids(state_dir: Path) -> frozenset[str]:
    return frozenset(
        rec.dispatch_id
        for rec in dispatch_worktree.load_worktrees(state_dir)
        if rec.status == "active"
    )


def _repos(host: host_config.HostConfig, state_dir: Path) -> tuple[Path, ...]:
    found = {path for path in host.projects if path.is_dir()}
    for rec in dispatch_worktree.load_worktrees(state_dir):
        repo = Path(rec.repo)
        if repo.is_dir():
            found.add(repo)
    return tuple(sorted(found))


def run_for_pass(
    *,
    apply: bool,
    dry_run: bool,
    host_sessions: bool,
    state_dir: Path | None = None,
    git: Runner | None = None,
) -> CleanupResult:
    """Preview unless ``apply`` is set and ``dry_run`` is not."""
    do_apply = apply and not dry_run
    return run_cleanup(
        CleanupOptions(
            dry_run=not do_apply,
            apply=do_apply,
            host_sessions=host_sessions,
            state_dir=state_dir,
            git=git,
        )
    )


def append_markdown(markdown: str, result: CleanupResult) -> str:
    """Append the cleanup summary to a garden digest."""
    return f"{markdown.rstrip()}\n\n## Cleanup\n\n{result.summary_line()}\n"


def configure_flags(cmd: object) -> None:
    """Register ``--apply`` and ``--host-sessions`` on a parser."""
    add = getattr(cmd, "add_argument", None)
    if not callable(add):
        return
    _ = add(
        "--apply",
        action="store_true",
        help="apply bounded state, tmp, worktree, and optional host-session cleanup",
    )
    _ = add(
        "--host-sessions",
        action="store_true",
        help="include conservative host-session log and cache retention",
    )


def run_cleanup(opts: CleanupOptions | None = None) -> CleanupResult:
    """Preview or apply bounded cleanup using host.toml and portable fallbacks."""
    cfg = CleanupOptions() if opts is None else opts
    host = host_config.load_host_config() if cfg.host is None else cfg.host
    apply = cfg.apply and not cfg.dry_run
    state = paths.state_dir() if cfg.state_dir is None else cfg.state_dir
    git = make_runner("git") if cfg.git is None else cfg.git
    state_res = cleanup_state.prune_state(state, host.state_retention_days, apply=apply)
    tmp_res = cleanup_tmp.clean_dead_tmp(host.fast_tmp / "agent-ops", dry_run=not apply)
    trees = cleanup_worktrees.reap_dispatch_worktrees(
        _repos(host, state),
        apply=apply,
        active_ids=_active_ids(state),
        git=git,
    )
    want_hosts = host.host_sessions if cfg.host_sessions is None else cfg.host_sessions
    sessions = (
        cleanup_sessions.clean_host_sessions(
            retention_days=host.host_session_retention_days,
            apply=apply,
            home=Path(os.environ.get("HOME") or Path.home()),
        )
        if want_hosts
        else cleanup_sessions.SessionCleanup()
    )
    return CleanupResult(
        dry_run=not apply,
        state_removed=state_res.removed,
        tmp_removed=len(tmp_res.removed),
        worktrees_reaped=trees.reaped,
        worktrees_refused=trees.refused,
        host_sessions_removed=len(sessions.removed),
    )

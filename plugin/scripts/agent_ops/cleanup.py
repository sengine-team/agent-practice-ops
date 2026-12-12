from __future__ import annotations

import json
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


@dataclass(frozen=True)
class CleanupOptions:
    dry_run: bool = True
    apply: bool = False
    host_sessions: bool | None = None
    state_dir: Path | None = None
    host: host_config.HostConfig | None = None
    git: Runner | None = None


@dataclass(frozen=True)
class CleanupResult:
    dry_run: bool
    state_removed: int = 0
    tmp_removed: int = 0
    worktrees_reaped: tuple[str, ...] = ()
    worktrees_refused: tuple[str, ...] = ()
    host_sessions_removed: int = 0

    def summary_line(self) -> str:
        tag = "cleanup (dry-run)" if self.dry_run else "cleanup"
        return f"{tag}: state {self.state_removed} removed; tmp {self.tmp_removed} removed; worktrees {len(self.worktrees_reaped)} reaped / {len(self.worktrees_refused)} refused; host sessions {self.host_sessions_removed} removed"

    def to_dict(self) -> dict[str, object]:
        return {
            "dry_run": self.dry_run,
            "state_removed": self.state_removed,
            "tmp_removed": self.tmp_removed,
            "worktrees_reaped": list(self.worktrees_reaped),
            "worktrees_refused": list(self.worktrees_refused),
            "host_sessions_removed": self.host_sessions_removed,
        }


def _state_dir(explicit: Path | None) -> Path:
    override = os.environ.get("AGENT_OPS_STATE_DIR", "").strip()
    if override:
        return Path(override).expanduser()
    return explicit if explicit is not None else paths.state_dir()


def _resolved(
    opts: CleanupOptions | None,
) -> tuple[CleanupOptions, host_config.HostConfig, bool]:
    cfg = CleanupOptions() if opts is None else opts
    host = host_config.load_host_config() if cfg.host is None else cfg.host
    return cfg, host, cfg.apply and not cfg.dry_run


def _store_ok(store: Path) -> bool:
    if not store.is_file():
        return True
    try:
        return isinstance(json.loads(store.read_text(encoding="utf-8")), list)
    except (OSError, UnicodeError, json.JSONDecodeError):
        return False


def _repos(
    host: host_config.HostConfig, records: list[dispatch_worktree.DispatchWorktree]
) -> tuple[Path, ...]:
    found = {path for path in host.projects if path.is_dir()}
    found.update(Path(rec.repo) for rec in records if Path(rec.repo).is_dir())
    return tuple(sorted(found))


def run_for_pass(
    *,
    apply: bool,
    dry_run: bool,
    host_sessions: bool,
    state_dir: Path | None = None,
    git: Runner | None = None,
) -> CleanupResult:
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
    return f"{markdown.rstrip()}\n\n## Cleanup\n\n{result.summary_line()}\n"


def configure_flags(cmd: object) -> None:
    add = getattr(cmd, "add_argument", None)
    if not callable(add):
        return
    _ = add("--apply", action="store_true", help="apply bounded cleanup")
    _ = add(
        "--host-sessions", action="store_true", help="include host-session retention"
    )


def run_cleanup(opts: CleanupOptions | None = None) -> CleanupResult:
    cfg, host, apply = _resolved(opts)
    state = _state_dir(cfg.state_dir)
    git = make_runner("git") if cfg.git is None else cfg.git
    state_res = cleanup_state.prune_state(state, host.state_retention_days, apply=apply)
    tmp_res = cleanup_tmp.clean_dead_tmp(host.tmp_root, dry_run=not apply)
    store_ok = _store_ok(state / "dispatch-worktrees.json")
    records = dispatch_worktree.load_worktrees(state) if store_ok else []
    trees = (
        cleanup_worktrees.reap_dispatch_worktrees(
            _repos(host, records),
            apply=apply,
            active_ids=frozenset(
                rec.dispatch_id for rec in records if rec.status == "active"
            ),
            git=git,
        )
        if store_ok
        else cleanup_worktrees.WorktreeCleanup(refused=("store unreadable",))
    )
    sessions = (
        cleanup_sessions.clean_host_sessions(
            retention_days=host.host_session_retention_days,
            apply=apply,
            home=Path(os.environ.get("HOME") or Path.home()),
        )
        if host.host_sessions or bool(cfg.host_sessions)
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

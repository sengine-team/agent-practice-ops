from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import (
    cleanup_live,
    cleanup_sessions,
    cleanup_state,
    cleanup_tmp,
    cleanup_worktrees,
    dispatch_worktree,
    host_config,
    merge_holds,
)
from agent_ops.commands import Runner, make_runner

if TYPE_CHECKING:
    from collections.abc import Sequence

HerdrSnapshot = cleanup_live.HerdrSnapshot
load_dispatch_launches = cleanup_live.load_dispatch_launches


@dataclass(frozen=True)
class CleanupOptions:
    dry_run: bool = True
    apply: bool = False
    apply_worktrees: bool | None = None
    host_sessions: bool | None = None
    state_dir: Path | None = None
    host: host_config.HostConfig | None = None
    git: Runner | None = None
    herdr: Runner | None = None
    herdr_snapshot: HerdrSnapshot | None = None
    closed_panes: frozenset[str] = frozenset()
    now: float | None = None


@dataclass(frozen=True)
class CleanupResult:
    dry_run: bool
    state_removed: int = 0
    tmp_removed: int = 0
    worktrees_reaped: tuple[str, ...] = ()
    worktrees_refused: tuple[str, ...] = ()
    host_sessions_removed: int = 0
    branches_pruned: tuple[str, ...] = ()
    dirty_brief_ids: tuple[str, ...] = ()
    dirty_handoff_ids: tuple[str, ...] = ()
    worktrees_applied: bool = False

    def summary_line(self) -> str:
        tag = "cleanup (dry-run)" if self.dry_run else "cleanup"
        wt_note = " (applied)" if self.dry_run and self.worktrees_applied else ""
        parts = [
            f"state {self.state_removed} removed",
            f"tmp {self.tmp_removed} removed",
            (
                f"worktrees {len(self.worktrees_reaped)} reaped / "
                f"{len(self.worktrees_refused)} refused{wt_note}"
            ),
            f"host sessions {self.host_sessions_removed} removed",
        ]
        if self.branches_pruned:
            parts.append(f"branches {len(self.branches_pruned)} pruned")
        if self.dirty_brief_ids:
            parts.append(f"dirty reports {len(self.dirty_brief_ids)} division(s)")
        return f"{tag}: {'; '.join(parts)}"

    def to_dict(self) -> dict[str, object]:
        return {
            "dry_run": self.dry_run,
            "worktrees_applied": self.worktrees_applied,
            "state_removed": self.state_removed,
            "tmp_removed": self.tmp_removed,
            "worktrees_reaped": list(self.worktrees_reaped),
            "worktrees_refused": list(self.worktrees_refused),
            "branches_pruned": list(self.branches_pruned),
            "dirty_brief_ids": list(self.dirty_brief_ids),
            "dirty_handoff_ids": list(self.dirty_handoff_ids),
            "host_sessions_removed": self.host_sessions_removed,
        }


def _resolved(
    opts: CleanupOptions | None,
) -> tuple[CleanupOptions, host_config.HostConfig, bool, bool]:
    cfg = CleanupOptions() if opts is None else opts
    host = host_config.load_host_config() if cfg.host is None else cfg.host
    apply_all = cfg.apply and not cfg.dry_run
    apply_wt = (
        apply_all
        if cfg.apply_worktrees is None
        else (cfg.apply_worktrees and not cfg.dry_run)
    )
    return cfg, host, apply_all, apply_wt


def _store_ok(store: Path) -> bool:
    if not store.is_file():
        return True
    try:
        return isinstance(json.loads(store.read_text(encoding="utf-8")), list)
    except (OSError, UnicodeError, json.JSONDecodeError):
        return False


def _repos(
    host: host_config.HostConfig,
    records: Sequence[dispatch_worktree.DispatchWorktree],
    *,
    include_host_projects: bool,
) -> tuple[Path, ...]:
    found = {path for path in host.projects if include_host_projects and path.is_dir()}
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


def _resolve_live_herdr(cfg: CleanupOptions) -> cleanup_live.LiveHerdr | None:
    if cfg.herdr_snapshot is not None:
        return cleanup_live.live_herdr_from_rows(
            cfg.herdr_snapshot.panes, cfg.herdr_snapshot.agents, cfg.closed_panes
        )
    herdr = make_runner("herdr") if cfg.herdr is None else cfg.herdr
    return cleanup_live.live_herdr(herdr, cfg.closed_panes)


def _reap_worktrees_pass(
    cfg: CleanupOptions,
    host: host_config.HostConfig,
    state: Path,
    git: Runner,
    apply_wt: bool,
) -> tuple[cleanup_worktrees.WorktreeCleanup, tuple[str, ...], tuple[str, ...]]:
    if not _store_ok(state / "dispatch-worktrees.json"):
        return cleanup_worktrees.WorktreeCleanup(refused=("store unreadable",)), (), ()
    live = _resolve_live_herdr(cfg)
    if live is None:
        return (
            cleanup_worktrees.WorktreeCleanup(
                refused=("herdr unavailable",), incomplete=True
            ),
            (),
            (),
        )
    try:
        held_keys = frozenset(
            hold.key for hold in merge_holds.load_holds(state) if hold.released is None
        )
    except (merge_holds.HoldStoreError, OSError, UnicodeError):
        return (
            cleanup_worktrees.WorktreeCleanup(
                refused=("merge hold store unreadable",), incomplete=True
            ),
            (),
            (),
        )
    records = dispatch_worktree.load_worktrees(state)
    moment = time.time() if cfg.now is None else cfg.now
    include_host = cleanup_worktrees.include_host_projects(state, cfg.host)
    scope = cleanup_worktrees.ReapScope(
        apply=apply_wt,
        active_ids=cleanup_live.active_dispatch_ids(records, state, live, moment),
        live_run_ids=cleanup_live.live_run_ids(state),
        live_cwds=live.cwds,
        divisions_by_dispatch={
            r.dispatch_id: r.division for r in records if r.division
        },
        pending_integration_ids=frozenset(
            r.dispatch_id for r in records if r.status == "active"
        ),
        held_keys=held_keys,
    )
    trees = cleanup_worktrees.reap_worktrees(
        _repos(host, records, include_host_projects=include_host), git, scope
    )
    if apply_wt:
        cleanup_worktrees.mark_reaped_records(
            records, frozenset(trees.reaped_dispatch_ids), state
        )
    reports = cleanup_worktrees.report_dirty_worktrees(
        trees, state_dir=state, dry_run=not apply_wt, now=moment
    )
    return (
        trees,
        tuple(r.brief_id for r in reports),
        tuple(r.handoff_id for r in reports),
    )


def run_cleanup(opts: CleanupOptions | None = None) -> CleanupResult:
    cfg, host, apply_all, apply_wt = _resolved(opts)
    state = cleanup_state.cleanup_state_dir(cfg.state_dir)
    git = make_runner("git") if cfg.git is None else cfg.git
    state_res = cleanup_state.prune_state(
        state, host.state_retention_days, apply=apply_all
    )
    tmp_res = cleanup_tmp.clean_dead_tmp(host.tmp_root, dry_run=not apply_all)
    trees, brief_ids, handoff_ids = _reap_worktrees_pass(
        cfg, host, state, git, apply_wt
    )
    sessions = (
        cleanup_sessions.clean_host_sessions(
            retention_days=host.host_session_retention_days,
            apply=apply_all,
            home=Path(os.environ.get("HOME") or Path.home()),
        )
        if host.host_sessions or bool(cfg.host_sessions)
        else cleanup_sessions.SessionCleanup()
    )
    return CleanupResult(
        dry_run=not apply_all,
        state_removed=state_res.removed,
        tmp_removed=len(tmp_res.removed),
        worktrees_reaped=trees.reaped,
        worktrees_refused=trees.refused,
        host_sessions_removed=len(sessions.removed),
        branches_pruned=trees.branches_pruned,
        dirty_brief_ids=brief_ids,
        dirty_handoff_ids=handoff_ids,
        worktrees_applied=apply_wt,
    )

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import (
    cleanup_events,
    cleanup_git,
    cleanup_gone,
    cleanup_live,
    cleanup_reaper,
    cleanup_sessions,
    cleanup_state,
    cleanup_supersession,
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
    records_closed: tuple[str, ...] = ()
    records_kept: tuple[str, ...] = ()

    def summary_line(self) -> str:
        tag = "cleanup (dry-run)" if self.dry_run else "cleanup"
        wt_note = " (applied)" if self.dry_run and self.worktrees_applied else ""
        wt = f"{len(self.worktrees_reaped)} reaped / {len(self.worktrees_refused)} refused{wt_note}"
        parts = [
            f"state {self.state_removed} removed",
            f"tmp {self.tmp_removed} removed",
            f"worktrees {wt}",
            f"host sessions {self.host_sessions_removed} removed",
        ]
        if self.branches_pruned:
            parts.append(f"branches {len(self.branches_pruned)} pruned")
        parts.extend(cleanup_gone.summary_parts(self.records_closed, self.records_kept))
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
            "records_closed": list(self.records_closed),
            "records_kept": list(self.records_kept),
        }


def _resolved(
    opts: CleanupOptions | None,
) -> tuple[CleanupOptions, host_config.HostConfig, bool, bool]:
    cfg = CleanupOptions() if opts is None else opts
    host = host_config.load_host_config() if cfg.host is None else cfg.host
    apply_all = cfg.apply and not cfg.dry_run
    wt_flag = cfg.apply_worktrees
    apply_wt = apply_all if wt_flag is None else (wt_flag and not cfg.dry_run)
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
    d = apply and not dry_run
    return run_cleanup(
        CleanupOptions(not d, d, None, host_sessions, state_dir, git=git)
    )


def append_markdown(markdown: str, result: CleanupResult) -> str:
    reasons = cleanup_worktrees.refused_reasons_line(result.worktrees_refused)
    suffix = f"\n{reasons}" if reasons else ""
    return f"{markdown.rstrip()}\n\n## Cleanup\n\n{result.summary_line()}{suffix}\n"


def configure_flags(cmd: object) -> None:
    add = getattr(cmd, "add_argument", None)
    if not callable(add):
        return
    _ = add("--apply", action="store_true", help="apply bounded cleanup")
    _ = add("--host-sessions", action="store_true", help="host-session retention")


def _resolve_live_herdr(cfg: CleanupOptions) -> cleanup_live.LiveHerdr | None:
    if (s := cfg.herdr_snapshot) is not None:
        return cleanup_live.live_herdr_from_rows(s.panes, s.agents, cfg.closed_panes)
    herdr = make_runner("herdr") if cfg.herdr is None else cfg.herdr
    return cleanup_live.live_herdr(herdr, cfg.closed_panes)


def _late_refusal(
    cfg: CleanupOptions,
    state: Path,
    moment: float,
    superseded: frozenset[str],
) -> cleanup_worktrees.cleanup_worktree_eval.LateRefusal:
    """Read Herdr, then the briefs, again just before one worktree is removed."""
    fresh = replace(cfg, herdr_snapshot=None)

    def why(ident: str, worktree: Path, branch: str) -> str:
        live = _resolve_live_herdr(fresh)
        if live is None:
            return "herdr unavailable"
        if not cleanup_events.briefs_readable(state):
            return "briefs unreadable"
        if not _store_ok(state / "dispatch-worktrees.json"):
            return "store unreadable"
        if {ident, branch} & (cleanup_events.waiting_dispatch_ids(state) - superseded):
            return "open brief"
        active = cleanup_live.active_dispatch_ids(
            dispatch_worktree.load_worktrees(state),
            state,
            live,
            moment,
            superseded_merged_ids=superseded,
        )
        busy = ident in active or cleanup_git.path_busy(worktree, live.cwds)
        return "live pane or agent" if busy else ""

    return why


def auto_reap_checker(
    state: Path,
    git: Runner,
    remote: bool = False,
    now: float | None = None,
) -> tuple[cleanup_reaper.CwdFilter, cleanup_reaper.AutoReapCheck]:
    """Build per-sweep cwd filter and auto-reap predicate for ``agent-ops clean``."""
    disabled = remote or not _store_ok(state / "dispatch-worktrees.json")
    return cleanup_reaper.auto_reap_checker(state, git, disabled=disabled, now=now)


def _reap_worktrees_pass(
    cfg: CleanupOptions,
    host: host_config.HostConfig,
    state: Path,
    git: Runner,
    apply_wt: bool,
) -> tuple[
    cleanup_worktrees.WorktreeCleanup, tuple[str, ...], cleanup_gone.GoneRecords
]:
    wt_cls = cleanup_worktrees.WorktreeCleanup
    if not (
        _store_ok(state / "dispatch-worktrees.json")
        and cleanup_events.briefs_readable(state)
    ):
        return wt_cls(refused=("store unreadable",)), (), cleanup_gone.GoneRecords()
    live = _resolve_live_herdr(cfg)
    if live is None:
        return (
            wt_cls(refused=("herdr unavailable",), incomplete=True),
            (),
            cleanup_gone.GoneRecords(),
        )
    try:
        holds = merge_holds.load_holds(state)
    except (merge_holds.HoldStoreError, OSError, UnicodeError):
        return (
            wt_cls(refused=("merge hold store unreadable",), incomplete=True),
            (),
            cleanup_gone.GoneRecords(),
        )
    moment = time.time() if cfg.now is None else cfg.now
    records = dispatch_worktree.load_worktrees(state)
    proofs = cleanup_supersession.resolve_cleanup_proofs(holds, records, state, moment)
    include_host = cleanup_worktrees.include_host_projects(state, cfg.host)
    divs = {r.dispatch_id: r.division for r in records if r.division}
    pending = frozenset(r.dispatch_id for r in records if r.status == "active")
    scope = cleanup_worktrees.ReapScope(
        apply=apply_wt,
        active_ids=cleanup_live.active_dispatch_ids(
            records,
            state,
            live,
            moment,
            superseded_merged_ids=frozenset(proofs.superseded),
        ),
        live_run_ids=cleanup_live.live_run_ids(state),
        live_cwds=live.cwds,
        divisions_by_dispatch=divs,
        pending_integration_ids=pending,
        dispatch_snapshot_ids=frozenset(r.dispatch_id for r in records),
        proofs=proofs,
        state_dir=state,
        now=moment,
        allow_force_prune=True,
        late_refusal=_late_refusal(cfg, state, moment, frozenset(proofs.superseded)),
    )
    trees = cleanup_worktrees.reap_worktrees(
        _repos(host, records, include_host_projects=include_host), git, scope
    )
    sweep = cleanup_gone.Sweep(
        state,
        git,
        live,
        moment,
        scope.live_run_ids,
        frozenset(proofs.superseded),
        frozenset(trees.reaped_dispatch_ids),
        cleanup_worktrees.live_checker(scope),
    )
    gone = cleanup_gone.close_gone(records, sweep, apply=apply_wt)
    reports = cleanup_worktrees.report_dirty_worktrees(
        trees, state_dir=state, dry_run=not apply_wt, now=moment
    )
    return trees, tuple(r.brief_id for r in reports), gone


def run_cleanup(opts: CleanupOptions | None = None) -> CleanupResult:
    cfg, host, apply_all, apply_wt = _resolved(opts)
    state = cleanup_state.cleanup_state_dir(cfg.state_dir)
    git = make_runner("git") if cfg.git is None else cfg.git
    st = cleanup_state.prune_state(state, host.state_retention_days, apply=apply_all)
    tmp_res = cleanup_tmp.clean_dead_tmp(host.tmp_root, dry_run=not apply_all)
    trees, bids, gone = _reap_worktrees_pass(cfg, host, state, git, apply_wt)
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
        not apply_all,
        st.removed,
        len(tmp_res.removed),
        trees.reaped,
        trees.refused,
        len(sessions.removed),
        trees.branches_pruned,
        bids,
        (),
        apply_wt,
        gone.closed,
        gone.kept,
    )

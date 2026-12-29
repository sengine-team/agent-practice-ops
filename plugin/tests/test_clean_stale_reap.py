"""Tests for reaping stale worker panes and auto-settling quiet read-only notices."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import TYPE_CHECKING, cast

from _clean_helpers import git, init_repo
from agent_ops import (
    clean_hold,
    clean_idle_store,
    clean_orphans,
    clean_stale_reap,
    clean_sweep,
    dispatch_worktree_store,
    notice_settle,
)
from agent_ops.brief_codec import Brief
from agent_ops.commands import CommandResult, make_runner

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from pathlib import Path

    from agent_ops.brief_codec import Severity

SHELL = 4242
DID = "d-20261228-0000-abcd"


@dataclass
class Herdr:
    """Herdr runner that reports one exited-agent pane and records closes."""

    fg: int = SHELL
    names: tuple[str, ...] = ("bash",)
    closed: list[str] = field(default_factory=list)
    live: list[dict[str, str]] = field(default_factory=list)
    listing: bool = True
    on_close: Callable[[], object] = lambda: None

    def __call__(self, args: Sequence[str]) -> CommandResult:
        if list(args[:2]) == ["pane", "close"]:
            self.closed.append(args[2])
            _ = self.on_close()
            return CommandResult(0, "", "")
        if list(args[1:]) == ["list"]:
            if not self.listing:
                return CommandResult(1, "", "herdr unavailable")
            rows = {"panes": self.live, "agents": self.live}
            return CommandResult(0, json.dumps({"result": rows}), "")
        procs = [{"pid": SHELL, "name": n} for n in self.names]
        info = {
            "shell_pid": SHELL,
            "foreground_process_group_id": self.fg,
            "foreground_processes": procs,
        }
        return CommandResult(0, json.dumps({"result": {"process_info": info}}), "")


@dataclass
class Hooks:
    procs: list[clean_orphans.Proc] = field(default_factory=list)
    killed: list[int] = field(default_factory=list)
    notices: list[tuple[str, str, str]] = field(default_factory=list)

    def notify(self, division: str, key: str, body: str) -> bool:
        """Like the real queue, drop a key this recipient already has."""
        if (division, key) not in {(d, k) for d, k, _ in self.notices}:
            self.notices.append((division, key, body))
        return True

    def build(self) -> clean_stale_reap.ReapHooks:
        return clean_stale_reap.ReapHooks(
            session_procs=lambda _sid: self.procs,
            kill=lambda pg, _sig: self.killed.append(pg),
            notify=self.notify,
        )


def repo_with_worktree(
    tmp_path: Path, *, dirty: bool = False, commit: bool = False
) -> Path:
    repo = tmp_path / "repo"
    init_repo(repo, "a.txt", branch="master")
    _ = git(repo, "config", "agent-ops.integrationBranch", "master")
    wt = tmp_path / "wt"
    _ = git(repo, "worktree", "add", "-q", "-b", f"dispatch/{DID}", str(wt))
    if commit:
        _ = (wt / "b.txt").write_text("b\n", "utf-8")
        _ = git(wt, "add", "b.txt")
        _ = git(wt, "commit", "-q", "-m", "work")
    if dirty:
        _ = (wt / "a.txt").write_text("changed\n", "utf-8")
        _ = (wt / "new.txt").write_text("untracked\n", "utf-8")
    return repo


def record(sd: Path, repo: Path, tmp_path: Path) -> None:
    rec = dispatch_worktree_store.DispatchWorktree(
        DID,
        "agent-practice",
        str(repo),
        str(tmp_path / "wt"),
        f"dispatch/{DID}",
        git(repo, "rev-parse", "HEAD"),
        f"ao-{DID}",
        1000.0,
    )
    dispatch_worktree_store.upsert_record(rec, sd)


def sweep_at(
    sd: Path, herdr: Herdr, reason: str, now: float, *, dry_run: bool = False
) -> clean_sweep.Sweep:
    hold = clean_hold.HoldContext(herdr, make_runner("git"), {}, 0.0, dry_run, sd)
    env = SimpleNamespace(
        machine="",
        moment=now,
        hold=hold,
        idle_ctx=clean_idle_store.load_idle_context(sd),
        agents_by_pane={},
    )
    acc = clean_sweep.SweepAcc()
    acc.hold.hold_pane("w:1", reason)
    opts = clean_sweep.CleanOptions(dry_run=dry_run)
    return clean_sweep.Sweep(cast("clean_sweep.PaneEnv", env), opts, herdr, acc)


def row(tmp_path: Path) -> list[dict[str, object]]:
    return [{"pane_id": "w:1", "workspace_id": "w", "cwd": str(tmp_path / "wt")}]


def _two_sweeps(
    tmp_path: Path, reason: str, hooks: Hooks, herdr: Herdr | None = None
) -> clean_sweep.Sweep:
    sd, herdr = tmp_path / "state", herdr or Herdr()
    first = sweep_at(sd, herdr, reason, 1000.0)
    clean_stale_reap.reap_stale(first, row(tmp_path), hooks.build())
    assert not herdr.closed, "a pane must stay open until its agent is gone 5 minutes"
    second = sweep_at(sd, herdr, reason, 1000.0 + clean_orphans.STALE_AGENT_SECONDS)
    clean_stale_reap.reap_stale(second, row(tmp_path), hooks.build())
    return second


def test_dirty_worktree_is_archived_closed_and_reported(tmp_path: Path) -> None:
    repo = repo_with_worktree(tmp_path, dirty=True)
    record(tmp_path / "state", repo, tmp_path)
    hooks = Hooks()
    sweep = _two_sweeps(tmp_path, "uncommitted worktree changes", hooks)
    assert "w:1" in sweep.acc.closed
    assert not (tmp_path / "wt").exists()
    refs = git(repo, "for-each-ref", "--format=%(refname)", "refs/archive/")
    assert refs.startswith(f"refs/archive/dispatch/{DID}/")
    assert git(repo, "show", f"{refs}:new.txt") == "untracked"
    assert git(repo, "show", f"{refs}:a.txt") == "changed"
    [(division, key, body)] = hooks.notices
    assert division == "agent-practice"
    assert key.startswith(f"clean-reap:{DID}:")
    assert refs in body
    [row] = dispatch_worktree_store.load_worktrees(tmp_path / "state")
    assert row.status == "reaped"


def test_unmerged_branch_tip_is_archived(tmp_path: Path) -> None:
    repo = repo_with_worktree(tmp_path, commit=True)
    record(tmp_path / "state", repo, tmp_path)
    hooks = Hooks()
    reason = f"waiting on merge: unmerged commits on dispatch/{DID}"
    sweep = _two_sweeps(tmp_path, reason, hooks)
    assert "w:1" in sweep.acc.closed
    ref = git(repo, "for-each-ref", "--format=%(refname)", "refs/archive/")
    assert git(repo, "rev-parse", ref) == git(repo, "rev-parse", f"dispatch/{DID}")
    assert len(hooks.notices) == 1


def test_relanded_branch_counts_as_merged_without_archive(tmp_path: Path) -> None:
    repo = repo_with_worktree(tmp_path, commit=True)
    _ = git(repo, "cherry-pick", f"dispatch/{DID}")
    record(tmp_path / "state", repo, tmp_path)
    hooks = Hooks()
    reason = f"cannot verify merge ancestry for dispatch/{DID}"
    sweep = _two_sweeps(tmp_path, reason, hooks)
    assert "patch-equivalent" in sweep.acc.closed["w:1"]
    assert git(repo, "for-each-ref", "refs/archive/") == ""
    assert not hooks.notices


def test_live_agent_keeps_pane_open(tmp_path: Path) -> None:
    repo = repo_with_worktree(tmp_path, dirty=True)
    record(tmp_path / "state", repo, tmp_path)
    herdr = Herdr(fg=SHELL + 1, names=("claude",))
    hooks = Hooks()
    sd = tmp_path / "state"
    for now in (1000.0, 2000.0):
        sweep = sweep_at(sd, herdr, "uncommitted worktree changes", now)
        clean_stale_reap.reap_stale(sweep, row(tmp_path), hooks.build())
    assert not herdr.closed
    assert (tmp_path / "wt").is_dir()


def test_orphaned_children_are_terminated_and_pane_reaped(tmp_path: Path) -> None:
    hooks = Hooks(
        procs=[(SHELL, SHELL, "bash"), (5001, 5000, "node"), (5002, 5000, "sleep")]
    )
    herdr = Herdr()
    sweep = _two_sweeps(tmp_path, clean_stale_reap.LIVE_CHILD, hooks, herdr)
    assert hooks.killed == [5000]
    assert herdr.closed == ["w:1"]
    assert "orphaned" in sweep.acc.closed["w:1"]


def test_agent_in_session_is_not_orphaned(tmp_path: Path) -> None:
    hooks = Hooks(procs=[(5001, 5000, "claude")])
    herdr = Herdr()
    _ = _two_sweeps(tmp_path, clean_stale_reap.LIVE_CHILD, hooks, herdr)
    assert not hooks.killed
    assert not herdr.closed


def _brief(
    severity: str = "info", work: str = "history", summary: str = "findings recorded"
) -> Brief:
    return Brief(
        "b-1",
        "agent-practice",
        "review done",
        summary,
        cast("Severity", severity),
        1.0,
        work=work,
    )


def _launch(sd: Path, mode: str) -> None:
    (sd / "dispatches").mkdir(parents=True)
    body = {"dispatch_id": DID, "mode": mode}
    _ = (sd / "dispatches" / f"{DID}.json").write_text(json.dumps(body), "utf-8")


def test_quiet_review_brief_settles(tmp_path: Path) -> None:
    _launch(tmp_path, "review")
    assert notice_settle.quiet_read_only(DID, _brief(), tmp_path)


def test_build_or_held_or_action_brief_does_not_settle(tmp_path: Path) -> None:
    _launch(tmp_path, "build")
    assert not notice_settle.quiet_read_only(DID, _brief(), tmp_path)
    other = tmp_path / "o"
    _launch(other, "investigate")
    assert notice_settle.quiet_read_only(DID, _brief(), other)
    assert not notice_settle.quiet_read_only(DID, _brief(work="action"), other)
    assert not notice_settle.quiet_read_only(DID, _brief(severity="decision"), other)
    held = _brief(summary="hold: waiting on owner")
    assert held.has_hold
    assert not notice_settle.quiet_read_only(DID, held, other)

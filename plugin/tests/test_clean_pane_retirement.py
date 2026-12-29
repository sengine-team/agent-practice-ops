"""Pane-only closure of a waiting finished worker, and what every sweep keeps."""

from __future__ import annotations

import json
from dataclasses import dataclass, field, replace
from types import SimpleNamespace
from typing import TYPE_CHECKING, cast, override

import pytest
from _clean_helpers import FakeHerdr, git, pane
from agent_ops import (
    briefs,
    clean,
    clean_hold,
    clean_idle_store,
    clean_orphans,
    clean_pane_retirement,
    clean_stale_panes,
    clean_stale_reap,
    clean_sweep,
    cleanup,
    cleanup_events,
    dispatch_worktree,
    host_config,
    merge_holds,
    paths,
    runs,
    verification_batch,
)
from agent_ops.commands import CommandResult, make_runner
from cleanup_worktree_helpers import commit_file, dw, init_repo, rec, sup_hold

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from pathlib import Path

    from agent_ops.clean_sweep import Sweep

NOW, FAR = 100_000.0, 10_000_000_000.0
DID, PID, AGENT = "d-conflict", "wAO:p1", "ao-d-conflict"
BRANCH = f"dispatch/{DID}"
EMPTY = "─" * 40 + "\n\u203a\n" + "─" * 40 + "\n"
BUSY = EMPTY + "2 background tasks\n"
CHILD: dict[str, object] = {"foreground_processes": [{"pid": 10, "argv": ["pytest"]}]}


def _write(path: Path, text: str) -> None:
    _ = path.write_text(text, encoding="utf-8")


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


@dataclass
class Herdr(FakeHerdr):
    """``agent get`` answers from the agent row plus ``now``; a close empties lists."""

    now: dict[str, object] = field(default_factory=dict[str, object])
    on_close: Callable[[], object] = lambda: None

    @override
    def __call__(self, args: Sequence[str]) -> CommandResult:
        if list(args[:2]) == ["agent", "get"]:
            found = self.agents[0] | self.now if self.agents else None
            return CommandResult(0, json.dumps({"result": {"agent": found}}), "")
        result = super().__call__(args)
        if list(args[:2]) == ["pane", "close"] and not result.returncode:
            _ = self.on_close()
            self.panes.clear()
            self.agents.clear()
        return result


@dataclass(frozen=True)
class World:
    state: Path
    repo: Path
    wt: Path
    tip: str
    brief: str
    herdr: Herdr

    def launch(self, **changes: object) -> None:
        row = {"dispatch_id": DID, "pane": PID, "agent": AGENT, "machine": "local"}
        target = self.state / "dispatches" / f"{DID}.json"
        target.parent.mkdir(exist_ok=True)
        _write(target, json.dumps(row | {"repo": str(self.repo)} | changes))

    def sweep(self, at: float = NOW, *, dry_run: bool = False) -> clean.CleanResult:
        opts = clean.CleanOptions(dry_run=dry_run)
        return clean.run_clean(opts, now=at, runner=self.herdr, state_dir=self.state)

    def cleanup(self) -> cleanup.CleanupResult:
        opts = cleanup.CleanupOptions(
            dry_run=False,
            apply_worktrees=True,
            state_dir=self.state,
            host=host_config.HostConfig(projects=(self.repo,)),
            herdr_snapshot=cleanup.HerdrSnapshot(self.herdr.panes, self.herdr.agents),
            herdr=self.herdr,
            now=FAR,
        )
        return cleanup.run_cleanup(opts)

    def records(self) -> list[dispatch_worktree.DispatchWorktree]:
        return dispatch_worktree.load_worktrees(self.state)

    def status(self, status: dispatch_worktree.WorktreeStatus) -> None:
        dispatch_worktree.upsert_record(
            replace(self.records()[0], status=status), self.state
        )

    def close_panes(self) -> None:
        self.herdr.panes.clear()
        self.herdr.agents.clear()

    def resolve(self) -> None:
        _ = briefs.resolve_brief(self.brief, state_dir=self.state)

    def kept(self, records: list[dispatch_worktree.DispatchWorktree]) -> None:
        assert self.wt.is_dir()
        assert git(self.repo, "rev-parse", BRANCH) == self.tip
        assert self.records() == records
        assert self.brief in [b.id for b in briefs.list_briefs(state_dir=self.state)]
        assert not git(self.repo, "for-each-ref", "refs/archive/")


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    state, repo = tmp_path / "agent-ops", tmp_path / "repo"
    tip = init_repo(repo)
    wt = dw(repo, DID)
    dispatch_worktree.upsert_record(rec(DID, repo, wt, tip, status="conflict"), state)
    item = briefs.BriefInput("ap", "Stuck", "Why", "blocker", run_id=DID, notify=False)
    brief = briefs.add_brief(item, state_dir=state).id
    row = pane(PID, "done", cwd=wt)
    agent = row | {"agent": "codex", "name": AGENT, "terminal_id": "t1"}
    agent |= {"state_change_seq": 5, "interactive_ready": True}
    herdr = Herdr(
        panes=[row],
        agents=[agent],
        visible={PID: EMPTY},
        proc_info={PID: {"foreground_processes": []}},
    )
    made = World(state, repo, wt, tip, brief, herdr)
    made.launch()
    return made


def _events() -> list[dict[str, object]]:
    rows = map(json.loads, _read(paths.events_file()).splitlines())
    return [r for r in rows if r["kind"] == "pane-only-close"]


def _reason(world: World) -> str:
    return f"skipped {PID} (waiting on lead: open brief {world.brief})"


def test_close_keeps_work_on_this_sweep_and_the_next(world: World) -> None:
    records = world.records()
    first = world.sweep()
    assert world.herdr.closed_cmds == [["pane", "close", PID]]
    assert (first.closed_panes, first.held_panes) == ((PID,), ())
    assert any(line.startswith(f"closed {PID} ") for line in first.closure_lines)
    [event] = _events()
    expected = {"dispatch": DID, "pane": PID, "brief": world.brief, "tip": world.tip}
    assert expected.items() <= event.items()
    for result in (first, world.sweep(NOW + 60)):
        assert result.cleanup is not None
        assert result.cleanup.worktrees_reaped == result.cleanup.records_closed == ()
        world.kept(records)


def test_late_edit_after_the_close_stays_in_the_worktree(world: World) -> None:
    late = world.wt / "late.txt"
    world.herdr.on_close = lambda: _write(late, "late")
    records = world.records()
    for at in (NOW, NOW + 60, NOW + 120):
        _ = world.sweep(at)
        assert _read(late) == "late"
        world.kept(records)


def test_unmerged_commit_is_kept_with_an_open_brief(world: World) -> None:
    commit_file(world.wt, "b.txt", "work")
    made = replace(world, tip=git(world.wt, "rev-parse", "HEAD"))
    records = made.records()
    assert made.sweep().closed_panes == (PID,)
    _ = made.sweep(NOW + 60)
    made.kept(records)


def test_disk_cleanup_never_sees_the_pane_as_closed(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[cleanup.CleanupOptions] = []

    def spy(opts: cleanup.CleanupOptions) -> cleanup.CleanupResult:
        seen.append(opts)
        return cleanup.CleanupResult(dry_run=False)

    monkeypatch.setattr(cleanup, "run_cleanup", spy)
    assert world.sweep().closed_panes == (PID,)
    [opts] = seen
    assert opts.closed_panes == frozenset()
    assert opts.herdr_snapshot is not None
    assert [r["pane_id"] for r in opts.herdr_snapshot.panes or ()] == [PID]


def _files(state: Path) -> dict[Path, bytes]:
    found = (p for p in state.rglob("*") if p.is_file() and p.suffix != ".lock")
    return {p: p.read_bytes() for p in found}


def test_preview_closes_and_writes_nothing(world: World) -> None:
    before = _files(world.state)
    result = world.sweep(dry_run=True)
    assert any(x.startswith(f"would close {PID} ") for x in result.closure_lines)
    assert world.herdr.closed_cmds == []
    assert _files(world.state) == before


def test_failed_close_keeps_the_pane_held(world: World) -> None:
    world.herdr.fail_close = {PID}
    result = world.sweep()
    assert result.held_lines == (_reason(world),)
    assert f"{PID}: cannot close {PID}" in result.skipped_errors
    assert result.closed_panes == ()


def test_worker_that_changes_after_the_event_stays_open(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = runs.log_event

    def log(kind: str, **fields: object) -> None:
        real(kind, **fields)
        world.herdr.now["focused"] = True

    monkeypatch.setattr(runs, "log_event", log)
    assert world.sweep().held_lines == (_reason(world),)
    assert (len(_events()), world.herdr.closed_cmds) == (1, [])


def _draft(w: World) -> None:
    w.herdr.visible[PID] = EMPTY.replace("\u203a", "\u203a draft")


def _hold(w: World, key: str) -> None:
    held = merge_holds.new_hold(key, "wait", "lead")
    _ = merge_holds.add_hold(held, state_dir=w.state)


def _batch(w: World) -> verification_batch.Batch:
    batch = verification_batch.tracked_batch(w.repo, "master", make_runner("git"))
    assert batch is not None
    batch.folder.mkdir(parents=True, exist_ok=True)
    return batch


def _plan_batch(w: World) -> None:
    _batch(w).record("planned", dispatch=DID, previous=w.tip, candidate=w.tip)


DOUBTS: dict[str, Callable[[World], object]] = {
    "focused": lambda w: w.herdr.now.update(focused=True),
    "replaced": lambda w: w.herdr.now.update(terminal_id="t2"),
    "resumed": lambda w: w.herdr.now.update(agent_status="working"),
    "draft": _draft,
    "no process evidence": lambda w: w.herdr.proc_info.clear(),
    "dirty": lambda w: _write(w.wt / "new", "x"),
    "wrong branch": lambda w: git(w.wt, "checkout", "-qb", "other"),
    "no launch record": lambda w: (w.state / "dispatches" / f"{DID}.json").unlink(),
    "other repository": lambda w: w.launch(repo=str(w.state)),
    "other agent": lambda w: w.launch(agent="ao-other"),
    "record merged": lambda w: w.status("merged"),
    "hold on dispatch": lambda w: _hold(w, DID),
    "hold on branch": lambda w: _hold(w, BRANCH),
    "fence": lambda w: (w.state / f"retirement-{DID}.json").touch(),
    "pending batch": _plan_batch,
    "unreadable ledger": lambda w: _write(_batch(w).folder / "ledger.jsonl", "{bad"),
}


@pytest.mark.parametrize("case", DOUBTS)
def test_doubt_leaves_the_pane_open(
    world: World, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    _ = DOUBTS[case](world)
    records = world.records()
    with monkeypatch.context() as without_step:
        without_step.setattr(clean_pane_retirement, "retire", lambda *_a: None)
        original = world.sweep(dry_run=True).held_lines
    assert original
    assert world.sweep().held_lines == original
    assert world.herdr.closed_cmds == []
    assert not paths.events_file().is_file() or not _events()
    world.kept(records)


type Loaded = tuple[Sweep, list[dict[str, object]]]


def _loaded(world: World, monkeypatch: pytest.MonkeyPatch) -> Loaded:
    """A real sweep's state, taken at the moment the step would run."""
    seen: list[Loaded] = []

    def capture(sweep: Sweep, rows: list[dict[str, object]]) -> None:
        seen.append((sweep, list(rows)))

    with monkeypatch.context() as patch:
        patch.setattr(clean_pane_retirement, "retire", capture)
        _ = world.sweep()
    assert seen[0][0].acc.hold.held == [PID]
    return seen[0]


LATE: dict[str, Callable[[World], object]] = {
    "child process": lambda w: w.herdr.proc_info.update({PID: CHILD}),
    "background work": lambda w: w.herdr.visible.update({PID: BUSY}),
    "unreadable holds": lambda w: _write(merge_holds.store_path(w.state), "{"),
    "brief resolved": World.resolve,
}


@pytest.mark.parametrize("case", LATE)
def test_step_repeats_checks_the_sweep_made_earlier(
    world: World, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    sweep, rows = _loaded(world, monkeypatch)
    _ = LATE[case](world)
    clean_pane_retirement.retire(sweep, rows)
    assert (sweep.acc.hold.held, sweep.acc.pane_only) == ([PID], {})
    assert world.herdr.closed_cmds == []


@pytest.mark.parametrize("case", ["remote", "forced", "excludes finished"])
def test_step_runs_only_in_an_ordinary_local_sweep(
    world: World, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    sweep, rows = _loaded(world, monkeypatch)
    forced = replace(sweep.opts, force=True)
    unfinished = replace(sweep.opts, include_done=False)
    changed = {
        "remote": replace(sweep, env=replace(sweep.env, machine="box")),
        "forced": replace(sweep, opts=forced),
        "excludes finished": replace(sweep, opts=unfinished),
    }[case]
    clean_pane_retirement.retire(changed, rows)
    assert world.herdr.closed_cmds == []
    clean_pane_retirement.retire(sweep, rows)
    assert world.herdr.closed_cmds == [["pane", "close", PID]]


def test_shutdown_all_uses_its_own_route(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[object] = []
    monkeypatch.setattr(clean_pane_retirement, "retire", lambda *a: calls.append(a))
    opts = clean.CleanOptions(shutdown_all=True, apply=True)
    _ = clean.run_clean(opts, now=NOW, runner=world.herdr, state_dir=world.state)
    assert calls == []


@pytest.mark.parametrize(("mode", "closes"), [("review", True), ("build", False)])
def test_worker_without_a_record_must_be_read_only(
    world: World, mode: str, closes: bool
) -> None:
    _ = git(world.repo, "worktree", "remove", str(world.wt))
    _write(world.state / "dispatch-worktrees.json", "[]")
    world.launch(mode=mode, write_paths=[])
    for row in (*world.herdr.panes, *world.herdr.agents):
        row["cwd"] = str(world.repo)
    _write(world.repo / "README.md", "dirty primary")
    result = world.sweep()
    assert (PID in result.closed_panes) == closes
    assert bool(world.herdr.closed_cmds) == closes


def test_close_takes_no_lock_and_works_while_the_repo_lock_is_held(
    world: World,
) -> None:
    with dispatch_worktree.dispatch_lock(world.repo, world.state, fail_fast=True):
        result = world.sweep()
    assert result.closed_panes == (PID,)
    assert result.cleanup is not None
    assert "repo: dispatch lock busy" in result.cleanup.worktrees_refused


@pytest.mark.parametrize("status", ["active", "conflict", "merged"])
def test_open_brief_protects_every_status_after_the_pane_is_gone(
    world: World, status: dispatch_worktree.WorktreeStatus
) -> None:
    world.status(status)
    records = world.records()
    world.close_panes()
    result = world.cleanup()
    assert (result.worktrees_reaped, result.records_closed) == ((), ())
    world.kept(records)


def test_open_brief_protects_record_and_branch_without_a_worktree(
    world: World,
) -> None:
    _ = git(world.repo, "worktree", "remove", str(world.wt))
    world.close_panes()
    result = world.cleanup()
    assert (result.records_closed, result.branches_pruned) == ((), ())
    assert [r.status for r in world.records()] == ["conflict"]
    assert git(world.repo, "rev-parse", BRANCH) == world.tip


def test_live_conflict_worker_without_a_brief_is_kept(world: World) -> None:
    world.resolve()
    (world.state / "dispatches" / f"{DID}.json").unlink()
    for row in (*world.herdr.panes, *world.herdr.agents):
        row["cwd"] = str(world.state)
    assert world.cleanup().worktrees_reaped == ()
    assert world.wt.is_dir()


def test_cleanup_reads_live_panes_before_briefs(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    order: list[str] = []

    def noting[**P, T](name: str, real: Callable[P, T]) -> Callable[P, T]:
        return lambda *a, **k: (order.append(name), real(*a, **k))[1]

    live = noting("live", cleanup.cleanup_live.live_herdr_from_rows)
    waiting = noting("briefs", cleanup_events.waiting_dispatch_ids)
    monkeypatch.setattr(cleanup.cleanup_live, "live_herdr_from_rows", live)
    monkeypatch.setattr(cleanup_events, "waiting_dispatch_ids", waiting)
    _ = world.cleanup()
    assert order[:2] == ["live", "briefs"]


def test_unreadable_briefs_stop_worktree_cleanup(world: World) -> None:
    world.resolve()
    _write(world.state / "briefs" / "other.json", "{")
    world.close_panes()
    assert world.cleanup().worktrees_refused == ("store unreadable",)
    assert world.wt.is_dir()


def _reap(w: World, reason: str, waiting: dict[str, str] | None = None) -> Sweep:
    """Two stale sweeps over pane ``w:2``, whose agent exited in the worktree."""
    info = {"shell_pid": 1, "foreground_process_group_id": 1}
    info["foreground_processes"] = [{"pid": 1, "name": "bash"}]
    herdr = FakeHerdr([], proc_info={"w:2": info})
    git_run = make_runner("git")
    hooks = clean_stale_reap.ReapHooks(
        session_procs=lambda _sid: [], notify=lambda *_a: None
    )
    rows = [{"pane_id": "w:2", "workspace_id": "w", "cwd": str(w.wt)}]
    ctx = clean_idle_store.load_idle_context(w.state)
    if waiting is not None:
        ctx = replace(ctx, waiting=waiting)
    for at in (FAR, FAR + clean_orphans.STALE_AGENT_SECONDS):
        cwds, check = cleanup.auto_reap_checker(w.state, git_run, now=at)
        hold = clean_hold.HoldContext(
            herdr,
            git_run,
            {},
            0.0,
            False,
            w.state,
            waiting=ctx.waiting,
            cwd_filter=cwds,
            auto_reap=check,
        )
        env = SimpleNamespace(
            machine="", moment=at, hold=hold, idle_ctx=ctx, agents_by_pane={}
        )
        acc = clean_sweep.SweepAcc()
        acc.hold.hold_pane("w:2", reason)
        typed = cast("clean_sweep.PaneEnv", env)
        sweep = clean_sweep.Sweep(typed, clean_sweep.CleanOptions(), herdr, acc)
        clean_stale_panes.reap(sweep, rows, hooks)
    return sweep


def test_stale_reap_of_a_second_pane_keeps_late_edits(world: World) -> None:
    _write(world.wt / "late", "late")
    records = world.records()
    assert _reap(world, "uncommitted worktree changes").acc.closed == {}
    assert _read(world.wt / "late") == "late"
    world.kept(records)


def test_stale_reap_sees_a_brief_filed_after_the_sweep_began(world: World) -> None:
    records = world.records()
    assert _reap(world, "unmerged commits", waiting={}).acc.closed == {}
    world.kept(records)


def test_stale_reap_removes_nothing_when_briefs_are_unreadable(world: World) -> None:
    world.resolve()
    _write(world.state / "briefs" / "other.json", "{")
    assert _reap(world, "unmerged commits").acc.closed == {}
    assert world.wt.is_dir()
    assert "w:2" in _reap(world, clean_hold.LIVE_CHILD).acc.closed
    assert world.wt.is_dir()


def test_stale_reap_still_clears_a_verified_superseded_worker(world: World) -> None:
    tree = world.repo / ".worktrees" / "dispatch-d-new"
    newer = rec("d-new", world.repo, tree, world.tip, ts=15.0, status="merged")
    _ = git(world.repo, "branch", newer.branch)
    dispatch_worktree.upsert_record(newer, world.state)
    sup_hold(world.state, DID, "d-new", world.tip, 20)
    assert "w:2" in _reap(world, "unmerged commits").acc.closed
    assert not world.wt.exists()


def test_batch_membership_is_exact_or_unknown(world: World) -> None:
    git_run = make_runner("git")
    read = dispatch_worktree.pending_batch_dispatch_ids
    assert read(world.repo, git_run) == frozenset()
    _plan_batch(world)
    assert read(world.repo, git_run) == {DID}
    _batch(world).record("planned", previous="a", candidate="b")
    assert read(world.repo, git_run) is None


def test_resolving_the_brief_returns_the_worktree_to_cleanup(world: World) -> None:
    world.close_panes()
    assert world.cleanup().worktrees_reaped == ()
    world.resolve()
    (world.state / "dispatches" / f"{DID}.json").unlink()
    assert world.cleanup().worktrees_reaped == (DID,)
    assert not world.wt.exists()

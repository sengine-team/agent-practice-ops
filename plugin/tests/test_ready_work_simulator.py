"""Deterministic division-run simulator: a desk never idles while ready work exists.

Each scenario drives the real ``desk_ready.wake_idle_ready`` with a stepped clock,
a fake Herdr agent list, and state files on disk. No LLM runs; a scripted lead
acknowledges each ready-work notice and dispatches or closes work by rule.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

import pytest
from agent_ops import (
    briefs,
    desk_ready,
    desk_rearm,
    divisions,
    handoffs,
    inbox_delivery,
    merge_holds,
    ready_work_evidence,
    wake,
)
from agent_ops.commands import CommandResult
from agent_ops.jsontypes import JsonObject

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

DIV = "agent-practice"
START = 1_800_000_000.0
STEP = 600.0


@pytest.fixture(autouse=True)
def _isolated_projects_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENT_OPS_PROJECTS_ROOT", str(tmp_path))


def _hid(n: int) -> str:
    return f"h-20261220-1{n:03d}-{n:04x}"


def _rid(n: int) -> str:
    return f"r-20261220-2{n:03d}-{n:04x}"


@dataclass
class Sim:
    """State files, a clock and live workers for one division."""

    repo: Path
    loaded: dict[str, divisions.Division]
    now: float = START
    rows: list[JsonObject] = field(default_factory=list[JsonObject])
    workers: dict[str, JsonObject] = field(default_factory=dict[str, JsonObject])
    worktrees: list[JsonObject] = field(default_factory=list[JsonObject])
    notices: list[set[str]] = field(default_factory=list[set[str]])
    last_message: str = ""
    keys: dict[frozenset[str], str] = field(default_factory=dict[frozenset[str], str])

    @property
    def root(self) -> Path:
        return divisions.state_path()

    def _save(self) -> None:
        divisions.write_json_list(self.root / "handoffs" / f"{DIV}.json", self.rows)
        divisions.write_json_list(self.root / "dispatch-worktrees.json", self.worktrees)

    def handoff(self, hid: str, title: str) -> None:
        self.rows.append(
            JsonObject(
                id=hid,
                division=DIV,
                title=title,
                message="do it",
                created=self.now - 900,
                delivered=self.now - 600,
                done=None,
                run_length="",
            )
        )
        self._save()

    def _row(self, hid: str) -> JsonObject:
        return next(r for r in self.rows if r.get("id") == hid)

    def close(self, hid: str) -> None:
        self._row(hid)["done"] = self.now
        self._save()

    def start(self, run_id: str, hid: str) -> None:
        """Launch a run worker for ``hid`` and link the run to the handoff."""
        run_dir = self.root / "runs" / run_id
        run_dir.mkdir(parents=True, exist_ok=True)
        _ = (run_dir / "run.json").write_text(
            json.dumps({"id": run_id, "title": f"work for {hid}"}), encoding="utf-8"
        )
        row = self._row(hid)
        linked = row.get("runs")
        row["runs"] = [*(linked if isinstance(linked, list) else []), run_id]
        self.workers[run_id] = JsonObject(
            name=f"ao-{run_id}",
            pane_id=f"p-{run_id}",
            agent_status="working",
            workspace_id="wA",
            cwd=str(self.repo / ".worktrees" / f"run-{run_id}-worker"),
        )
        self._save()

    def finish(self, run_id: str) -> None:
        """The worker exits and integration records its merge."""
        del self.workers[run_id]
        self.worktrees.append(
            JsonObject(
                division=DIV,
                dispatch_id=run_id,
                status="merged",
                created_at=self.now,
            )
        )
        self._save()

    def ghost(self, dispatch_id: str, hid: str) -> None:
        """An ``active`` worktree row whose worker is long gone."""
        self.worktrees.append(
            JsonObject(
                division=DIV,
                dispatch_id=dispatch_id,
                status="active",
                task=f"Build per handoff {hid}",
                created_at=self.now - 7200,
            )
        )
        self._save()

    def _herdr(self, args: Sequence[str]) -> CommandResult:
        agents: list[JsonObject] = [
            JsonObject(name="ovr-ap", agent_status="idle", workspace_id="wH"),
            *self.workers.values(),
        ]
        if tuple(args[:2]) == ("agent", "list"):
            return CommandResult(0, json.dumps({"result": {"agents": agents}}))
        if tuple(args[:2]) == ("workspace", "list"):
            spaces = [{"workspace_id": "wA", "label": "ap:ao"}]
            return CommandResult(0, json.dumps({"result": {"workspaces": spaces}}))
        return CommandResult(0, "{}")

    def tick(self) -> set[str] | None:
        """Advance the clock one step; return the IDs a new notice names, if any."""
        self.now += STEP
        woken = desk_ready.wake_idle_ready("ap", self.now, herdr=self._herdr)
        if not woken:
            return None
        fresh = [
            item
            for item in handoffs.list_handoffs(DIV, inbox=True)
            if item.done is None
        ]
        assert len(fresh) == 1
        self.last_message = fresh[0].message
        assert handoffs.acknowledge(fresh[0], now=self.now) is not None
        ids = {
            i.removeprefix("handoff ")
            for i in desk_ready.snapshot_items(fresh[0].message)
        }
        self.notices.append(ids)
        fp = fresh[0].message.split("[", 1)[1].split("]", 1)[0]
        self.keys[frozenset(ids)] = f"ready-work:{DIV}:{fp}"
        return ids

    def cover(self, ids: set[str]) -> None:
        """Defer only the named items against a specific outstanding decision."""
        key = self.keys[frozenset(ids)]
        choice = briefs.add_brief(
            briefs.BriefInput(DIV, "Owner choice", key, "decision"),
            now=self.now,
            state_dir=self.root,
        )
        summary = "\n".join(
            f"defer authority {choice.id} {item}" for item in sorted(ids)
        )
        _ = briefs.add_brief(
            briefs.BriefInput(DIV, "Waiting for choice", summary, "decision"),
            now=self.now,
            state_dir=self.root,
        )


@pytest.fixture
def sim(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Sim:
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    loaded = divisions.parse_divisions({DIV: {"short": "ap", "repos": [str(repo)]}})
    monkeypatch.setattr(divisions, "load_divisions", lambda *_a, **_k: loaded)
    return Sim(repo, loaded)


def _blocker(sim: Sim, title: str, run_id: str = "") -> str:
    brief = briefs.add_brief(
        briefs.BriefInput(DIV, title, "stuck", "blocker", run_id=run_id),
        now=sim.now - 600,
        state_dir=sim.root,
    )
    return f"blocker {brief.id}"


def _quiet(sim: Sim, ticks: int = 6) -> None:
    for _ in range(ticks):
        assert sim.tick() is None


def test_multi_step_handoff_wakes_again_after_its_wave_merges(sim: Sim) -> None:
    h = _hid(1)
    sim.handoff(h, "Two-wave build")
    assert sim.tick() == {h}
    sim.start(_rid(1), h)
    sim.start(_rid(2), h)
    _quiet(sim, 3)
    sim.finish(_rid(1))
    _quiet(sim, 2)
    sim.finish(_rid(2))
    # Wave 1 merged; the handoff is still open, so the lead must hear about it.
    assert sim.tick() == {h}
    sim.start(_rid(3), h)
    _quiet(sim, 2)
    sim.finish(_rid(3))
    sim.close(h)
    _quiet(sim)


def test_covering_one_blocker_never_silences_other_lanes(sim: Sim) -> None:
    blocker = _blocker(sim, "Needs owner input")
    assert sim.tick() == {blocker}
    sim.cover({blocker})
    _quiet(sim, 3)
    h = _hid(2)
    sim.handoff(h, "Independent fix")
    assert sim.tick() == {h}
    _quiet(sim, 3)


def test_ghost_active_worktree_rows_do_not_suppress_wakes(sim: Sim) -> None:
    h = _hid(3)
    sim.handoff(h, "Ready while ghosts linger")
    sim.ghost("d-20261220-0100-dead", h)
    sim.ghost("d-20261220-0101-beef", "unrelated")
    assert sim.tick() == {h}


def test_multi_wave_refills_until_queue_is_truly_empty(sim: Sim) -> None:
    pending = [_hid(n) for n in range(10, 14)]
    for h in pending[:2]:
        sim.handoff(h, f"Batch {h}")
    dispatched: list[str] = []
    runs: dict[str, str] = {}
    arrivals = iter(pending[2:])
    for step in range(40):
        ids = sim.tick()
        for h in sorted(ids or ()):
            run_id = _rid(20 + len(dispatched))
            sim.start(run_id, h)
            runs[run_id] = h
            dispatched.append(h)
        if step % 2 and (late := next(arrivals, None)):
            sim.handoff(late, f"Late {late}")  # new work lands mid-run
        if runs and step % 3 == 2:
            run_id = min(runs)  # workers finish one by one
            sim.finish(run_id)
            sim.close(runs.pop(run_id))
        if not runs and len(dispatched) == len(pending):
            break
    assert sorted(dispatched) == pending
    assert all(r.get("done") is not None for r in sim.rows)
    _quiet(sim)


def test_held_work_never_hides_independent_ready_work(sim: Sim) -> None:
    held_h, free_h = _hid(30), _hid(31)
    sim.handoff(held_h, "Held by owner")
    held_run = "d-20261220-0300-0aaa"
    _ = merge_holds.add_hold(
        merge_holds.new_hold(held_h, "owner hold", "lead"), state_dir=sim.root
    )
    _ = merge_holds.add_hold(
        merge_holds.new_hold(held_run, "config guard", "lead"), state_dir=sim.root
    )
    _ = _blocker(sim, "Guarded dispatch", run_id=held_run)
    _quiet(sim, 2)
    sim.handoff(free_h, "Independent")
    assert sim.tick() == {free_h}
    _quiet(sim, 3)


def test_empty_queue_never_wakes(sim: Sim) -> None:
    _quiet(sim, 10)
    assert sim.notices == []


def test_all_live_queue_never_wakes(sim: Sim) -> None:
    for n in (40, 41):
        sim.handoff(_hid(n), "Running")
        sim.start(_rid(n), _hid(n))
    _quiet(sim, 10)
    assert sim.notices == []


def test_all_covered_queue_never_wakes(sim: Sim) -> None:
    first, second = _blocker(sim, "A"), _blocker(sim, "B")
    assert sim.tick() == {first, second}
    sim.cover({first, second})
    _quiet(sim, 10)
    assert sim.notices == [{first, second}]


def test_lead_gets_parallel_candidates_but_no_implicit_launch(sim: Sim) -> None:
    first, second, held = _hid(1), _hid(2), _hid(3)
    for hid in (first, second, held):
        sim.handoff(hid, "Independent change")
    _ = merge_holds.add_hold(
        merge_holds.new_hold(held, "owner hold", "lead"), state_dir=sim.root
    )
    assert sim.tick() == {first, second}
    assert f"Check handoff {first}, handoff {second}" in sim.last_message
    assert "agent-ops dispatch-batch" in sim.last_message
    assert "--write-path" in sim.last_message
    assert held not in sim.last_message
    assert "Limit off." in sim.last_message
    assert not sim.workers


def test_released_hold_wakes_once_and_does_not_oscillate_1a(
    sim: Sim, monkeypatch: pytest.MonkeyPatch
) -> None:
    h = _hid(50)
    sim.handoff(h, "Hold release once")
    assert sim.tick() == {h}
    key = sim.keys[frozenset({h})]
    hold = merge_holds.add_hold(
        merge_holds.new_hold(key, "temporary hold", "lead"), state_dir=sim.root
    )
    _quiet(sim, 3)
    # Release the hold at the current simulated clock time.
    monkeypatch.setattr(merge_holds.time, "time", lambda: sim.now)
    released = merge_holds.release_hold(hold.id, {}, state_dir=sim.root)
    assert isinstance(released, merge_holds.Hold)
    assert released.released == sim.now
    # First tick after release wakes once; subsequent ticks must stay quiet.
    assert sim.tick() == {h}
    _quiet(sim, 6)


def test_deferral_cycle_and_expiry_respect_cooldown_1b(sim: Sim) -> None:
    a, b, downstream = "992e948ca270", "6d11c400b810", _hid(51)
    sim.handoff(a, "Cycle node A")
    sim.handoff(b, "Cycle node B")
    sim.handoff(downstream, "Downstream of cycle")
    assert sim.tick() == {a, b, downstream}
    # Create the 992e948ca270 <-> 6d11c400b810 deferral cycle plus a downstream item.
    summary = (
        f"defer dependency {b} handoff {a}\n"
        f"defer dependency {a} handoff {b}\n"
        f"defer dependency {b} handoff {downstream}"
    )
    _ = briefs.add_brief(
        briefs.BriefInput(DIV, "Cyclic deferral", summary, "decision"),
        now=sim.now + 10.0,
        state_dir=sim.root,
    )
    evidence = ready_work_evidence.deferrals(DIV, sim.root)
    assert evidence.cyclic == {f"handoff {a}", f"handoff {b}"}
    assert evidence.waiting == {f"handoff {downstream}"}
    # Within DEFERRAL_REWAKE_COOLDOWN_S (1800s; STEP=600s), two ticks stay quiet.
    _quiet(sim, 2)
    # Third tick reaches +1800s and wakes the cyclic pair once (not downstream).
    assert sim.tick() == {a, b}
    # Immediately after re-announcing, cooldown suppresses rapid re-wakes again.
    _quiet(sim, 2)


def test_unackable_notice_rearm_respects_cooldown_2a(
    sim: Sim, monkeypatch: pytest.MonkeyPatch
) -> None:
    notice = handoffs.add_handoff(
        handoffs.HandoffInput(DIV, "Unackable", "stuck notice", inbox=True),
        now=sim.now,
    )
    assert notice.delivered is None
    arm_calls: list[list[str]] = []

    def fake_arm(_queue: str, _agent: str, batch: Sequence[handoffs.Handoff]) -> bool:
        arm_calls.append([item.id for item in batch])
        return True

    monkeypatch.setattr(wake, "arm_pointer", fake_arm)
    # First tick arms once; next two ticks (+600s, +1200s) stay in cooldown.
    assert sim.tick() is None
    assert sim.tick() is None
    assert sim.tick() is None
    assert arm_calls == [[notice.id]]
    # Next tick reaches +1800s (REARM_COOLDOWN_S) and re-arms once more.
    assert sim.tick() is None
    assert arm_calls == [[notice.id], [notice.id]]
    assert desk_rearm.REARM_COOLDOWN_S == 1800.0


def test_bind_session_closes_superseded_notices_without_split_brain_2b(
    sim: Sim,
) -> None:
    _ = inbox_delivery.bind_session(DIV, "claude", "s1", enrolled=True)
    notice = handoffs.add_handoff(
        handoffs.HandoffInput(DIV, "Old notice", "for s1", inbox=True),
        now=sim.now,
    )
    origin = inbox_delivery.Origin(sender="desk", provenance="test", receipt="r-1")
    assert inbox_delivery.track_notice(notice, origin)
    assert inbox_delivery.load(DIV).messages[notice.id].state == "queued"
    # Rotating to a new session fails the ledger record AND closes the handoff.
    _ = inbox_delivery.bind_session(DIV, "claude", "s2", enrolled=True)
    msg = inbox_delivery.load(DIV).messages[notice.id]
    assert (msg.state, msg.detail) == ("failed", inbox_delivery.GENERATION_MISMATCH)
    closed = handoffs.find_handoff(notice.id)
    assert closed is not None
    assert closed.done is not None
    # No unread/split-brain notice remains to block or spin future ticks.
    assert [
        item for item in handoffs.list_handoffs(DIV, inbox=True) if item.done is None
    ] == []

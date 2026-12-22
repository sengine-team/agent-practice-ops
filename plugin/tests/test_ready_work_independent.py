"""Ready-work wake keeps naming independent handoffs while unrelated work runs."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest
from agent_ops import (
    briefs,
    desk_ready,
    division_ready,
    division_ready_plan_units,
    division_ready_stall,
    divisions,
    handoffs,
)
from agent_ops.commands import CommandResult
from agent_ops.gitrun import run_git
from agent_ops.jsontypes import JsonObject
from test_ready_work import _commit_plan, _divs, _init_repo

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

NOW = 1_800_000_000.0
DIV = "agent-practice"
H_FREE = "h-20261218-2243-306e"
H_TAKEN = "h-20261218-2200-aaaa"


def _setup(tmp_path: Path) -> tuple[Path, Path, dict[str, divisions.Division]]:
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    loaded = divisions.parse_divisions({DIV: {"short": "ap", "repos": [str(repo)]}})
    root = tmp_path / "state"
    divisions.write_json_list(
        root / "handoffs" / f"{DIV}.json",
        [
            {
                "id": hid,
                "division": DIV,
                "title": title,
                "message": "do it",
                "created": NOW - 9000,
                "delivered": NOW - 7200,
                "done": None,
                "run_length": "",
            }
            for hid, title in ((H_FREE, "Fix wake"), (H_TAKEN, "Other fix"))
        ],
    )
    return repo, root, loaded


def _queue(root: Path, task: str) -> None:
    divisions.atomic_write(
        root / "dispatch-queue.json",
        json.dumps(
            {"queue": [{"id": "d-20261218-2300-bbbb", "division": DIV, "task": task}]}
        ),
    )


def _scope(
    root: Path,
    loaded: dict[str, divisions.Division],
    agents: Sequence[JsonObject] = (),
) -> division_ready.ReadyScope:
    index = division_ready.load_activity_index(root, loaded, agents)
    return division_ready.ReadyScope(root, NOW, activity=index)


@pytest.mark.parametrize(
    ("task", "expected"),
    [
        ("Merge unrelated branch", (H_FREE, H_TAKEN)),
        (f"Build per handoff {H_TAKEN}", (H_FREE,)),
    ],
)
def test_queued_dispatch_suppresses_only_the_handoffs_it_names(
    tmp_path: Path, task: str, expected: tuple[str, ...]
) -> None:
    _, root, loaded = _setup(tmp_path)
    _queue(root, task)
    items = division_ready.ready_work_items(loaded[DIV], loaded, _scope(root, loaded))
    assert tuple(i.split(":", 1)[0].removeprefix("handoff ") for i in items) == expected


def test_live_run_claims_handoffs_named_in_its_run_record(tmp_path: Path) -> None:
    repo, root, loaded = _setup(tmp_path)
    run_id = "r-20261218-2301-cccc"
    run_dir = root / "runs" / run_id
    run_dir.mkdir(parents=True)
    _ = (run_dir / "run.json").write_text(
        json.dumps({"id": run_id, "title": f"units for {H_TAKEN}"}), encoding="utf-8"
    )
    agents = [
        JsonObject(
            pane_id="p1",
            agent_status="working",
            cwd=str(repo / ".worktrees" / f"run-{run_id}-worker"),
        )
    ]
    items = division_ready.ready_work_items(
        loaded[DIV], loaded, _scope(root, loaded, agents)
    )
    assert items == (f"handoff {H_FREE}: Fix wake",)


def test_owner_question_still_silences_everything(tmp_path: Path) -> None:
    _, root, loaded = _setup(tmp_path)
    divisions.write_json_list(
        root / "decisions.json",
        [{"id": "q-1", "division": DIV, "active": True, "cleared": None}],
    )
    assert (
        division_ready.ready_work_items(loaded[DIV], loaded, _scope(root, loaded)) == ()
    )
    assert division_ready_stall.stall_findings(root, loaded, NOW) == {}


def test_stall_finding_flags_independent_work_beside_unrelated_dispatch(
    tmp_path: Path,
) -> None:
    _, root, loaded = _setup(tmp_path)
    assert division_ready_stall.stall_findings(root, loaded, NOW) == {}
    _queue(root, f"Build per handoff {H_TAKEN}")
    assert division_ready_stall.stall_findings(root, loaded, NOW) == {
        DIV: [
            f"ready-idle ({DIV}): 1 independent handoff(s) waited over 60m "
            f"while only unrelated work ran: {H_FREE}"
        ]
    }
    assert division_ready_stall.stall_findings(root, loaded, NOW - 4000) == {}


@pytest.mark.parametrize("store", ["paused-divisions.json", "preempted-divisions.json"])
def test_stall_finding_skips_paused_divisions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, store: str
) -> None:
    _, root, loaded = _setup(tmp_path)
    _queue(root, "unrelated merge")
    monkeypatch.setattr(divisions, "state_path", lambda: root)
    agents = [JsonObject(name="some-other-desk", agent_status="idle")]
    assert (
        f"agent-ops desks wake {DIV}"
        in division_ready_stall.stall_findings(root, loaded, NOW, agents)[DIV][0]
    )
    divisions.write_json_list(root / store, [{"division": DIV, "since": NOW - 60}])
    assert division_ready_stall.stall_findings(root, loaded, NOW, agents) == {}
    (root / store).unlink()
    assert DIV in division_ready_stall.stall_findings(root, loaded, NOW, agents)


def test_live_stall_findings_reads_herdr_agents(tmp_path: Path) -> None:
    _, root, loaded = _setup(tmp_path)
    _queue(root, "unrelated merge")
    calls: list[list[str]] = []

    def exec_fn(cmd: Sequence[str], _cwd: Path | None) -> CommandResult:
        calls.append(list(cmd))
        return CommandResult(1, "", "no herdr")

    pairs = division_ready_stall.live_stall_findings(root, loaded, NOW, exec_fn)
    assert calls == [["herdr", "agent", "list"]]
    assert [div for div, _ in pairs] == [DIV]
    assert H_FREE in pairs[0][1]
    assert H_TAKEN in pairs[0][1]


def test_stall_finding_excludes_parked_sprawl_and_counts_distinct_ids(
    tmp_path: Path,
) -> None:
    _, root, loaded = _setup(tmp_path)
    _queue(root, "unrelated merge")
    urgent = "garden-sprawl-urgent"
    parked = "garden-sprawl-parked"
    divisions.write_json_list(
        root / "handoffs" / f"{DIV}.json",
        [
            {
                "id": hid,
                "title": title,
                "priority": priority,
                "delivered": NOW - 7200,
            }
            for hid, title, priority in (
                (parked, "Refactor parked debt", "low"),
                (urgent, "Refactor urgent debt", "high"),
                (H_FREE, "Fix wake", "normal"),
                (H_FREE, "Duplicate with another title", "normal"),
                (H_TAKEN, "Generic low-priority work", "low"),
            )
        ],
    )
    assert division_ready_stall.stall_findings(root, loaded, NOW) == {
        DIV: [
            f"ready-idle ({DIV}): 3 independent handoff(s) waited over 60m "
            f"while only unrelated work ran: {urgent}, {H_FREE}, {H_TAKEN}"
        ]
    }


def test_stall_finding_limits_ids_but_keeps_total(tmp_path: Path) -> None:
    _, root, loaded = _setup(tmp_path)
    _queue(root, "unrelated merge")
    ids = [f"garden-sprawl-{i:064x}" for i in range(50)]
    divisions.write_json_list(
        root / "handoffs" / f"{DIV}.json",
        [{"id": hid, "delivered": NOW - 7200} for hid in ids],
    )
    (line,) = division_ready_stall.stall_findings(root, loaded, NOW)[DIV]
    assert "50 independent handoff(s)" in line
    assert line.endswith(f"{', '.join(ids[:6])}, (44 more)")
    assert len(line.encode("utf-8")) < 700


def test_stall_finding_names_missing_lead(tmp_path: Path) -> None:
    _, root, loaded = _setup(tmp_path)
    _queue(root, f"Build per handoff {H_TAKEN}")
    lead = divisions.agent_name(loaded[DIV])
    other: JsonObject = {"name": "ao-build-other", "agent_status": "working"}
    absent = division_ready_stall.stall_findings(root, loaded, NOW, [other])
    assert absent[DIV][0].endswith(
        f"{H_FREE}; lead {lead} is not running, start it with "
        f"`agent-ops desks wake {DIV}`"
    )
    present: JsonObject = {"name": lead, "agent_status": "idle"}
    found = division_ready_stall.stall_findings(root, loaded, NOW, [other, present])
    assert found[DIV][0].endswith(H_FREE)


def test_plan_unit_finding_uses_landed_receipts_and_exact_dispatch_claims(
    tmp_path: Path,
) -> None:
    repo = _init_repo(tmp_path / "repo")
    _, loaded = _divs(repo)
    root = divisions.state_path()
    name = "docs/plans/work.md"
    _ = _commit_plan(
        repo,
        "work.md",
        "---\nstatus: active\n---\n"
        "## Implementation units\n"
        "| id | title | depends_on |\n"
        "| --- | --- | --- |\n"
        "| prep | Prepare | |\n"
        "| build | Build | prep |\n"
        "| audit | Audit | prep |\n",
        NOW,
    )
    sha = (run_git(str(repo), "rev-parse", "HEAD") or "").strip()
    key = f"{repo}/{name}"
    receipts = root / "verification" / "receipts.jsonl"
    receipts.parent.mkdir(parents=True)
    receipt: dict[str, object] = {
        "repo": str(repo),
        "plan": name,
        "commit": "f" * 40,
        "units": [{"id": "prep", "verdict": "shipped"}],
    }
    _ = receipts.write_text(json.dumps(receipt) + "\n")

    def scan() -> set[str]:
        return set(division_ready_plan_units.findings(root, loaded, []))

    assert scan() == {f"{key}#prep"}
    receipt["commit"] = sha
    _ = receipts.write_text(json.dumps(receipt) + "\n")
    assert scan() == {f"{key}#build", f"{key}#audit"}

    queue = root / "dispatch-queue.json"
    _ = queue.write_text(
        json.dumps(
            {
                "queue": [
                    {
                        "id": "d-queued",
                        "repo": str(repo),
                        "mode": "build",
                        "task": f"Build {name}#build",
                        "queued_at": NOW,
                    }
                ]
            }
        )
    )
    assert scan() == {f"{key}#audit"}
    receipt["units"] = [
        {"id": "build", "verdict": "shipped"},
        {"id": "audit", "verdict": "shipped"},
    ]
    with receipts.open("a") as handle:
        _ = handle.write(json.dumps(receipt) + "\n")
    assert scan() == set()


def test_plan_unit_escalates_once_after_thirty_minutes() -> None:
    root = divisions.state_path()
    findings = {"repo/plan#u1": ("agent-practice", "plan-unit-incomplete: plan#u1")}

    def notices() -> int:
        return len(handoffs.list_handoffs("oversee", inbox=True))

    division_ready_stall.escalate_plan_findings(root, findings, NOW)
    division_ready_stall.escalate_plan_findings(root, findings, NOW + 1799)
    assert notices() == 0
    division_ready_stall.escalate_plan_findings(root, findings, NOW + 1800)
    division_ready_stall.escalate_plan_findings(root, findings, NOW + 2100)
    assert notices() == 1
    division_ready_stall.escalate_plan_findings(root, {}, NOW + 2400)
    division_ready_stall.escalate_plan_findings(root, findings, NOW + 2700)
    assert notices() == 1
    division_ready_stall.escalate_plan_findings(root, findings, NOW + 4500)
    assert notices() == 2


_TABLE = (
    "## Implementation units\n"
    "| id | title | depends_on |\n"
    "| --- | --- | --- |\n"
    "| prep | Prepare | |\n"
    "| build | Build | prep |\n"
)


@pytest.mark.parametrize(
    ("front", "flagged"),
    [
        ("---\nstatus: active\n---\n", True),
        ("---\nstatus: approved\n---\n", True),
        ("---\nstatus: draft\n---\n", False),
        ("---\nstatus: implemented\n---\n", False),
        ("---\nstatus: superseded\n---\n", False),
        ("", False),
        ("# Title\nstatus: active\n", False),
    ],
)
def test_plan_unit_scan_skips_plans_that_are_not_active_or_approved(
    tmp_path: Path, front: str, flagged: bool
) -> None:
    repo = _init_repo(tmp_path / "repo")
    _, loaded = _divs(repo)
    _ = _commit_plan(repo, "work.md", front + _TABLE, NOW)
    found = set(division_ready_plan_units.findings(divisions.state_path(), loaded, []))
    expected = {f"{repo}/docs/plans/work.md#prep"} if flagged else set()
    assert found == expected


def test_plan_unit_coverage_by_live_worker_merged_record_and_legacy_task(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _init_repo(tmp_path / "repo")
    _, loaded = _divs(repo)
    root = divisions.state_path()
    name = "docs/plans/work.md"
    _ = _commit_plan(repo, "work.md", "---\nstatus: active\n---\n" + _TABLE, NOW)
    key = f"{repo}/{name}"

    def scan(agents: Sequence[JsonObject] = ()) -> set[str]:
        return set(division_ready_plan_units.findings(root, loaded, agents))

    assert scan() == {f"{key}#prep"}

    live = {(repo.resolve(), name, "prep")}
    monkeypatch.setattr(
        division_ready_plan_units, "live_units", lambda _agents: set(live)
    )
    assert scan() == set()
    live.clear()

    tasks: dict[Path, list[tuple[str, str]]] = {
        repo.resolve(): [("merged", f"Build {name}#prep")]
    }
    monkeypatch.setattr(division_ready_plan_units, "dispatch_tasks", lambda _r: tasks)
    assert scan() == {f"{key}#prep", f"{key}#build"}

    tasks[repo.resolve()] = [("merged", f"Build {name} unit `prep`")]
    assert scan() == {f"{key}#prep", f"{key}#build"}
    tasks[repo.resolve()].append(("active", f"Build {name} Unit build now"))
    assert scan() == {f"{key}#prep"}
    tasks[repo.resolve()][-1] = ("active", f"Build {name} unit build-extra")
    assert scan() == {f"{key}#prep", f"{key}#build"}


def test_live_units_maps_active_run_worker_to_recorded_plan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agent_ops import division_ready_plan_activity, units_store

    repo = tmp_path / "repo"
    rows: list[tuple[Path, str, str]] = [(repo, "r-1", "build")]
    monkeypatch.setattr(
        division_ready_plan_activity, "working_units", lambda _agents: iter(rows)
    )

    class _Units:
        plan = "docs/plans/work.md"

    monkeypatch.setattr(
        units_store,
        "load_units",
        lambda _repo, run: _Units() if run == "r-1" else None,
    )
    assert division_ready_plan_activity.live_units([]) == {
        (repo.resolve(), "docs/plans/work.md", "build")
    }
    rows[0] = (repo, "r-unknown", "build")
    assert division_ready_plan_activity.live_units([]) == set()


def test_plan_unit_flood_sends_one_notice_per_division() -> None:
    root = divisions.state_path()
    findings = {
        f"repo/plan{n:02}#u{n}": ("agent-practice", f"line {n}") for n in range(40)
    } | {f"other/plan#u{n}": ("scans", f"line {n}") for n in range(3)}

    def inbox() -> list[str]:
        return [h.message for h in handoffs.list_handoffs("oversee", inbox=True)]

    division_ready_stall.escalate_plan_findings(root, findings, NOW)
    division_ready_stall.escalate_plan_findings(root, findings, NOW + 1800)
    notes = inbox()
    assert len(notes) == 2
    big = next(n for n in notes if "(agent-practice)" in n)
    assert "40 ready unit(s)" in big
    assert big.endswith("(35 more)")
    findings["repo/new#x"] = ("agent-practice", "late")
    division_ready_stall.escalate_plan_findings(root, findings, NOW + 3700)
    assert len(inbox()) == 2


def test_plan_unit_pause_resets_the_count(monkeypatch: pytest.MonkeyPatch) -> None:
    from agent_ops import division_pause

    root = divisions.state_path()
    findings = {"repo/plan#u1": ("agent-practice", "line")}
    paused: set[str] = set()
    monkeypatch.setattr(division_pause, "paused", lambda: frozenset(paused))
    division_ready_stall.escalate_plan_findings(root, findings, NOW)
    paused.add("agent-practice")
    division_ready_stall.escalate_plan_findings(root, findings, NOW + 1000)
    paused.clear()
    division_ready_stall.escalate_plan_findings(root, findings, NOW + 1800)
    assert handoffs.list_handoffs("oversee", inbox=True) == []
    division_ready_stall.escalate_plan_findings(root, findings, NOW + 3600)
    assert len(handoffs.list_handoffs("oversee", inbox=True)) == 1


HID = "h-20261220-1704-a183"
RUNS = ("d-20261220-1705-992b", "d-20261220-1706-0c06")


def _setup_runs(
    root: Path, tmp_path: Path, *, ended: float = NOW - 3600
) -> dict[str, divisions.Division]:
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True, exist_ok=True)
    loaded = divisions.parse_divisions({DIV: {"short": "ap", "repos": [str(repo)]}})
    divisions.write_json_list(
        root / "handoffs" / f"{DIV}.json",
        [
            {
                "id": HID,
                "division": DIV,
                "title": "Owner backlog order",
                "message": "do every step",
                "created": NOW - 9000,
                "delivered": NOW - 7200,
                "done": None,
                "run_length": "",
                "runs": list(RUNS),
            }
        ],
    )
    divisions.write_json_list(
        root / "dispatch-worktrees.json",
        [
            {
                "dispatch_id": run,
                "division": DIV,
                "status": "merged",
                "created_at": NOW - 7000,
                "ended_at": ended,
            }
            for run in RUNS
        ],
    )
    return loaded


def _run_items(
    root: Path,
    loaded: dict[str, divisions.Division],
    agents: Sequence[JsonObject] = (),
    moment: float = NOW,
) -> tuple[str, ...]:
    index = division_ready.load_activity_index(root, loaded, agents)
    scope = division_ready.ReadyScope(root, moment, activity=index)
    return division_ready.ready_work_items(loaded[DIV], loaded, scope)


def test_handoff_whose_runs_all_merged_is_ready_after_grace(tmp_path: Path) -> None:
    root = tmp_path / "state"
    loaded = _setup_runs(root, tmp_path, ended=NOW - 60)
    assert _run_items(root, loaded) == ()
    later = NOW - 60 + division_ready.READY_GRACE_S
    assert _run_items(root, loaded, moment=later) == (
        f"handoff {HID}: Owner backlog order",
    )


def test_handoff_with_one_live_run_stays_claimed(tmp_path: Path) -> None:
    root = tmp_path / "state"
    loaded = _setup_runs(root, tmp_path)
    divisions.atomic_write(
        root / "dispatch-queue.json",
        json.dumps({"queue": [{"id": RUNS[0], "division": DIV, "task": "step 2"}]}),
    )
    assert _run_items(root, loaded) == ()
    _ = (root / "dispatch-queue.json").unlink()
    # A stale active record with no queued launch or worker does not hold it.
    divisions.patch_json_list(
        root / "dispatch-worktrees.json",
        lambda row: row.get("dispatch_id") == RUNS[0],
        {"status": "active"},
    )
    assert _run_items(root, loaded) == (f"handoff {HID}: Owner backlog order",)


def test_covered_blocker_key_still_wakes_for_finished_run_handoff(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = divisions.state_path()
    loaded = _setup_runs(root, tmp_path)
    handoff_rows = divisions.read_json_list(root / "handoffs" / f"{DIV}.json")
    divisions.write_json_list(root / "handoffs" / f"{DIV}.json", [])
    monkeypatch.setattr(divisions, "load_divisions", lambda *_a, **_k: loaded)

    def idle(args: Sequence[str]) -> CommandResult:
        agents = [{"name": "ovr-ap", "agent_status": "idle"}]
        if tuple(args[:2]) == ("agent", "list"):
            return CommandResult(0, json.dumps({"result": {"agents": agents}}))
        return CommandResult(0, json.dumps({"result": {"workspaces": []}}))

    blocker = briefs.BriefInput(DIV, "Lone blocker", "pending", "blocker")
    _ = briefs.add_brief(blocker, now=NOW - 600, state_dir=root)
    assert desk_ready.wake_idle_ready("ap", NOW, herdr=idle) == [DIV]
    [first] = handoffs.list_handoffs(DIV, inbox=True)
    assert handoffs.acknowledge(first, now=NOW + 10) is not None
    old_fp = first.message.split("[")[1].split("]")[0]
    key = f"ready-work:{DIV}:{old_fp}"
    cover = briefs.BriefInput(DIV, "Owner choice", key, "decision")
    _ = briefs.add_brief(cover, now=NOW + 20, state_dir=root)
    assert desk_ready.wake_idle_ready("ap", NOW + 60, herdr=idle) == []

    rows = divisions.read_json_list(root / "handoffs" / f"{DIV}.json")
    divisions.write_json_list(root / "handoffs" / f"{DIV}.json", rows + handoff_rows)
    assert desk_ready.wake_idle_ready("ap", NOW + 120, herdr=idle) == [DIV]
    [new] = [h for h in handoffs.list_handoffs(DIV, inbox=True) if h.id != first.id]
    assert HID in new.message
    assert new.message.split("[")[1].split("]")[0] != old_fp


def test_scoped_question_leaves_other_handoff_ready(tmp_path: Path) -> None:
    _, root, loaded = _setup(tmp_path)
    divisions.write_json_list(
        root / "decisions.json",
        [
            {
                "division": DIV,
                "id": "b-20261221-1234-abcd",
                "summary": H_TAKEN,
                "active": True,
            }
        ],
    )
    assert division_ready.ready_work_items(
        loaded[DIV], loaded, _scope(root, loaded)
    ) == (f"handoff {H_FREE}: Fix wake",)


def test_defer_only_while_dependency_pending(tmp_path: Path) -> None:
    from agent_ops.ready_work_evidence import deferrals

    _, root, _ = _setup(tmp_path)
    item = f"handoff {H_FREE}"
    _ = briefs.add_brief(
        briefs.BriefInput(
            DIV, "Waiting", f"defer dependency {H_TAKEN} {item}", "decision"
        ),
        now=NOW,
        state_dir=root,
    )
    assert deferrals(DIV, root).waiting == {item}
    divisions.write_json_list(root / "handoffs" / f"{DIV}.json", [])
    assert deferrals(DIV, root).reconsider == {item: NOW}

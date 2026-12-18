"""Ready-work wake keeps naming independent handoffs while unrelated work runs."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest
from agent_ops import division_ready, division_ready_stall, divisions
from agent_ops.commands import CommandResult
from agent_ops.jsontypes import JsonObject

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

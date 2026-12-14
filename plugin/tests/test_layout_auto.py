"""Sidebar order rule and the automatic, order-only layout pass."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest
from agent_ops import divisions, layout
from agent_ops.commands import CommandResult
from agent_ops.layout import WorkspaceRow, compute_order

if TYPE_CHECKING:
    from collections.abc import Sequence

    from agent_ops.commands import Runner


def _configured() -> dict[str, divisions.Division]:
    return divisions.parse_divisions(
        {
            "omarchy": {"short": "omarchy"},
            "books": {"short": "books"},
            "public-domain": {"short": "pd", "parent": "books"},
            "agent-practice": {"short": "ap"},
        }
    )


def _rows(raw: str) -> list[WorkspaceRow]:
    return [WorkspaceRow(*tok.split("/")) for tok in raw.split()]


def _labels(rows: Sequence[WorkspaceRow]) -> str:
    return " ".join(r.label for r in rows)


def test_each_ovr_is_followed_by_its_ao_below_oversee() -> None:
    rows = _rows(
        "w1/books:ao w2/omarchy:ovr w3/oversee:ao w4/ap:ovr w5/omarchy:ao "
        "w6/oversee w7/books:ovr w8/pd:ao w9/ap:ao w10/ovr:pd"
    )
    assert _labels(compute_order(rows, _configured())) == (
        "oversee oversee:ao omarchy:ovr omarchy:ao books:ovr books:ao "
        "ovr:pd pd:ao ap:ovr ap:ao"
    )


def test_ao_without_its_ovr_keeps_its_division_slot() -> None:
    rows = _rows("w1/ap:ovr w2/books:ao w3/oversee w4/omarchy:ovr w5/pd:ao")
    assert _labels(compute_order(rows, _configured())) == (
        "oversee omarchy:ovr books:ao pd:ao ap:ovr"
    )


def test_unmanaged_workspaces_sit_below_oversee_in_relative_order() -> None:
    rows = _rows(
        "w1/zeta w2/books:ovr w3/~ w4/oversee:ao w5/alpha w6/oversee w7/books:ao w8/mid"
    )
    ordered = compute_order(rows, _configured())
    assert _labels(ordered) == "oversee oversee:ao zeta ~ alpha mid books:ovr books:ao"


def test_stable_mode_keeps_worker_order_whatever_their_status() -> None:
    rows = _rows("w1/oversee/idle w2/ao/done w3/agent-runs:x/idle w4/misc:ao/working")
    by_status = compute_order(rows, _configured())
    stable = compute_order(rows, _configured(), by_activity=False)
    assert _labels(by_status) == "oversee misc:ao agent-runs:x ao"
    assert _labels(stable) == "oversee ao agent-runs:x misc:ao"


class _Herdr:
    def __init__(self, rows: Sequence[WorkspaceRow]) -> None:
        self.rows: list[WorkspaceRow] = list(rows)
        self.calls: list[list[str]] = []
        self.moves: list[tuple[str, int]] = []

    def runner(self) -> Runner:
        def run(args: Sequence[str]) -> CommandResult:
            self.calls.append(list(args))
            if args[:2] != ["workspace", "list"]:
                return CommandResult(1, "", "unexpected herdr call")
            listed = [
                {"workspace_id": w.workspace_id, "label": w.label} for w in self.rows
            ]
            return CommandResult(0, json.dumps({"result": {"workspaces": listed}}), "")

        return run

    def move(self, ws_id: str, index: int, _sock: str) -> None:
        self.moves.append((ws_id, index))
        row = next(r for r in self.rows if r.workspace_id == ws_id)
        self.rows.remove(row)
        self.rows.insert(index, row)


@pytest.fixture
def _auto_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AGENT_OPS_NO_AUTO_LAYOUT", raising=False)
    monkeypatch.setenv("HERDR_SOCKET_PATH", "/tmp/herdr-test.sock")


@pytest.mark.usefixtures("_auto_on")
def test_auto_layout_moves_only_workspaces_and_is_idempotent() -> None:
    fake = _Herdr(
        _rows("w1/oversee w2/omarchy:ovr w3/books:ovr w4/scratch w5/omarchy:ao")
    )
    assert layout.auto_layout(fake.runner(), fake.move, _configured()) == 2
    assert _labels(fake.rows) == "oversee scratch omarchy:ovr omarchy:ao books:ovr"
    assert fake.calls == [["workspace", "list"]]
    fake.calls.clear()
    assert layout.auto_layout(fake.runner(), fake.move, _configured()) == 0
    assert fake.calls == [["workspace", "list"]]
    assert len(fake.moves) == 2


@pytest.mark.usefixtures("_auto_on")
def test_auto_layout_never_creates_home_or_relabels() -> None:
    fake = _Herdr(_rows("w1/books:ovr w2/oversee"))
    _ = layout.auto_layout(fake.runner(), fake.move, _configured())
    assert _labels(fake.rows) == "oversee books:ovr"
    assert all(c[:2] == ["workspace", "list"] for c in fake.calls)


def test_auto_layout_is_off_under_pytest_by_default() -> None:
    fake = _Herdr(_rows("w1/books:ovr w2/oversee"))
    assert layout.auto_layout(fake.runner(), fake.move, _configured()) == 0
    assert fake.calls == []


@pytest.mark.usefixtures("_auto_on")
def test_auto_layout_swallows_herdr_failures() -> None:
    def broken(_args: Sequence[str]) -> CommandResult:
        return CommandResult(1, "", "no server")

    def boom(_ws: str, _idx: int, _sock: str) -> None:
        pytest.fail("must not move when listing failed")

    assert layout.auto_layout(broken, boom, _configured()) == 0


@pytest.mark.parametrize(
    ("argv", "expected"),
    [
        (["tick"], 1),
        (["clean"], 1),
        (["oversee"], 1),
        (["tick", "--dry-run"], 0),
        (["clean", "--dry-run"], 0),
        (["oversee", "--rotate"], 0),
        (["oversee", "--handoff-pane", "w1:p1"], 0),
        (["status"], 0),
    ],
)
def test_cli_settles_layout_after_creating_commands(
    monkeypatch: pytest.MonkeyPatch, argv: list[str], expected: int
) -> None:
    from agent_ops import cli

    calls: list[None] = []
    monkeypatch.setattr(layout, "auto_layout", lambda: calls.append(None) or 0)
    monkeypatch.setitem(cli._COMMANDS, argv[0], lambda *_a: 7)
    assert cli.main(argv) == 7
    assert len(calls) == expected

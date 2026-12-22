from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest
from agent_ops import cli, divisions, layout
from agent_ops.commands import CommandResult
from agent_ops.layout import WorkspaceRow, compute_order

if TYPE_CHECKING:
    from collections.abc import Sequence

    from agent_ops.commands import Runner

_SETTLE = (
    "tick=1 clean=1 oversee=1 chat|notes=1 tick|worker=0 status=0 tick|--dry-run=0"
    " clean|--dry-run=0 oversee|--rotate=0 oversee|--handoff-pane|w1:p1=0"
)


def _configured() -> dict[str, divisions.Division]:
    raw = {"omarchy": {"short": "omarchy"}, "books": {"short": "books"}}
    raw["public-domain"] = {"short": "pd", "parent": "books"}
    raw["agent-practice"] = {"short": "ap"}
    return divisions.parse_divisions(raw)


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
    assert _labels(compute_order(rows, _configured())) == (
        "oversee oversee:ao zeta ~ alpha mid books:ovr books:ao"
    )


def test_chat_workspace_pins_first_among_interactive_workspaces() -> None:
    rows = _rows(
        "w1/zeta w2/books:ovr w3/~ w4/oversee:ao w5/chat w6/oversee w7/alpha w8/ap:ovr"
    )
    assert _labels(compute_order(rows, _configured())) == (
        "oversee oversee:ao chat zeta ~ alpha books:ovr ap:ovr"
    )
    only_chat = _rows("w1/books:ovr w2/oversee:ao w3/chat w4/oversee")
    assert _labels(compute_order(only_chat, _configured())) == (
        "oversee oversee:ao chat books:ovr"
    )


def test_stable_mode_keeps_worker_order_whatever_their_status() -> None:
    rows = _rows("w1/oversee/idle w2/ao/done w3/agent-runs:x/idle w4/misc:ao/working")
    got = _labels(compute_order(rows, _configured()))
    assert got == "oversee misc:ao agent-runs:x ao"
    stable = compute_order(rows, _configured(), by_activity=False)
    assert _labels(stable) == "oversee ao agent-runs:x misc:ao"


class _Herdr:
    def __init__(self, rows: Sequence[WorkspaceRow]) -> None:
        self.rows, self.calls, self.moves = list(rows), [], []

    def runner(self) -> Runner:
        def run(args: Sequence[str]) -> CommandResult:
            self.calls.append(list(args))
            if args[:2] != ["workspace", "list"]:
                return CommandResult(1, "", "unexpected herdr call")
            out = [
                {"workspace_id": w.workspace_id, "label": w.label} for w in self.rows
            ]
            return CommandResult(0, json.dumps({"result": {"workspaces": out}}), "")

        return run

    def move(self, ws_id: str, index: int, _sock: str) -> None:
        self.moves.append((ws_id, index))
        i = next(n for n, r in enumerate(self.rows) if r.workspace_id == ws_id)
        self.rows.insert(index, self.rows.pop(i))


@pytest.fixture
def _auto_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AGENT_OPS_NO_AUTO_LAYOUT", raising=False)
    monkeypatch.setenv("HERDR_SOCKET_PATH", "/tmp/herdr-test.sock")


@pytest.mark.usefixtures("_auto_on")
def test_auto_layout_moves_only_workspaces_and_is_idempotent() -> None:
    rows = _rows("w1/oversee w2/omarchy:ovr w3/books:ovr w4/scratch w5/omarchy:ao")
    fake = _Herdr(rows)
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


@pytest.mark.parametrize("case", _SETTLE.split())
def test_cli_settles_layout_after_creating_commands(
    monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    spec, _, expected = case.rpartition("=")
    argv = spec.removesuffix("|worker").split("|")
    if spec.endswith("|worker"):
        monkeypatch.setenv("AGENT_OPS_DISPATCH_ID", "d-w")
    calls: list[None] = []
    monkeypatch.setattr(layout, "auto_layout", lambda: calls.append(None) or 0)
    monkeypatch.setitem(cli._COMMANDS, argv[0], lambda *_a: 7)
    assert cli.main(argv) == 7
    assert len(calls) == int(expected)


def test_urgent_login_workspace_always_first() -> None:
    from agent_ops.layout_order import WorkspaceRow, compute_order

    rows = [
        WorkspaceRow("w1", "oversee"),
        WorkspaceRow("w2", "chat"),
        WorkspaceRow("w3", "URGENT-agent-login"),
    ]
    assert compute_order(rows, {})[0].label == "URGENT-agent-login"

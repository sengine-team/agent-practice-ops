"""Retirement activation comes from config and fails closed."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest
from agent_ops import merge_holds
from agent_ops.retirement_config import RetirementExpectation

if TYPE_CHECKING:
    from pathlib import Path


@pytest.fixture(autouse=True)
def _config_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))


AUTHORIZED = '[retirement.authorizations]\nd-old = ["drained", "lead", "expert"]\n'


def toml_pin(pin: RetirementExpectation) -> str:
    rows = "".join(f"{key} = {json.dumps(value)}\n" for key, value in pin.items())
    return f"[retirement.pins.d-old]\n{rows}"


def configure(text: str) -> None:
    from agent_ops import divisions

    path = divisions.config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    _ = path.write_text(text, encoding="utf-8")


def _superseded(ident: str) -> merge_holds.Hold:
    return merge_holds.add_hold(
        merge_holds.new_hold(ident, "superseded by d-new", "lead", source="d-new")
    )


def test_retirement_tables_are_empty_by_default() -> None:
    _ = _superseded("d-old")
    table = merge_holds.retirement_table()
    assert (table.pins, table.authorizations, table.error) == ({}, {}, "")
    assert not merge_holds.fenced("d-old")


def test_retirement_tables_come_from_config() -> None:
    pin = RetirementExpectation(
        hold_id="mh-old",
        repo="repo",
        retired_tip="a" * 40,
        replacement_id="d-new",
        landed_oid="b" * 40,
        archive_ref="refs/archive/retired/d-old",
    )
    configure(toml_pin(pin) + AUTHORIZED)
    table = merge_holds.retirement_table()
    assert table.pins == {"d-old": pin}
    assert table.authorizations == {"d-old": ("drained", "lead", "expert")}
    assert merge_holds.fenced("dispatch/d-old")
    assert not merge_holds.fenced("d-other")


@pytest.mark.parametrize(
    "text",
    [
        "[retirement",
        "retirement = 1\n",
        "[retirement]\nother = 1\n",
        "[retirement]\npins = 1\n",
        '[retirement.pins.d-old]\nhold_id = "mh"\n',
        '[retirement.authorizations]\nd-old = ["one", "two"]\n',
        '[retirement.authorizations]\nd-old = ["one", "two", 3]\n',
        None,
    ],
)
def test_broken_retirement_table_retires_nothing_and_keeps_the_fence(
    text: str | None, capsys: pytest.CaptureFixture[str]
) -> None:
    from agent_ops import cli, divisions, paths

    hold = _superseded("d-old")
    if text is None:
        divisions.config_path().mkdir(parents=True)
    else:
        configure(text)
    assert merge_holds.retirement_table().error
    assert merge_holds.fenced("d-old")
    assert not merge_holds.fenced("d-unrelated")
    assert "verified retirement" in str(merge_holds.release_hold(hold.id, {}))
    assert cli.main(["dispatch-retire", "d-old", "--apply"]) == 1
    assert "retirement table" in capsys.readouterr().err
    assert "config-error" in paths.events_file().read_text(encoding="utf-8")


def test_started_retirement_stays_fenced_without_its_entry() -> None:
    from agent_ops import divisions

    journal = divisions.state_path() / "retirement-d-old.json"
    journal.parent.mkdir(parents=True, exist_ok=True)
    _ = journal.write_text("{}", encoding="utf-8")
    assert merge_holds.fenced("d-old")

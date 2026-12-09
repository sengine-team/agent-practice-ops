from __future__ import annotations

from typing import TYPE_CHECKING

from agent_ops import prompts, rotate
from agent_ops.commands import CommandResult

if TYPE_CHECKING:
    from pathlib import Path


def test_write_prompt_and_pointer(tmp_path: Path) -> None:
    path = prompts.write_prompt("ovr:ap / test", "Line 1\nLine 2  ", state_dir=tmp_path)
    assert path == tmp_path / "prompts" / "ovr-ap-test.md"
    assert path.read_text(encoding="utf-8") == "Line 1\nLine 2\n"
    assert prompts.prompt_pointer(path) == f"Read {path} and follow it."


def test_pick_oversee_host_defaults_to_hydrogen_and_uses_quota() -> None:
    kind, args = prompts.pick_oversee_host("oversee", "agy")
    assert kind == "agy"
    assert args == ("--model", prompts.OVERSEE_AGY_MODEL)

    kind2, args2 = prompts.pick_oversee_host("route", "agy")
    assert kind2 == "agy"
    assert args2 == ("--model", prompts.DIVISION_AGY_MODEL)

    def fake_quota(argv: object) -> CommandResult:
        return CommandResult(
            0,
            '{"kind": "grok", "model": "grok-4"}',
            "",
        )

    kind3, args3 = prompts.pick_oversee_host(
        "route", None, quota_runner=fake_quota, use_quota=True
    )
    assert kind3 == "grok"
    assert args3 == ("--model", "grok-4")


def test_rotation_action_2h_idle_and_4h_working_nudge(tmp_path: Path) -> None:
    rotate.record_session_start("ovr:ap", "wH2:p1", now=1000.0, state_dir=tmp_path)
    age_1h, nudged = rotate.session_info("ovr:ap", now=4600.0, state_dir=tmp_path)
    assert age_1h == 3600.0
    assert not nudged
    assert rotate.rotation_action("idle", age_1h, nudged) == "skip"
    assert rotate.rotation_action("idle", 7200.0, False) == "rotate"
    assert rotate.rotation_action("working", 7200.0, False) == "skip"
    assert rotate.rotation_action("working", 14400.0, False) == "nudge"
    rotate.mark_nudged("ovr:ap", now=15400.0, state_dir=tmp_path)
    _, nudged2 = rotate.session_info("ovr:ap", now=16000.0, state_dir=tmp_path)
    assert nudged2
    assert rotate.rotation_action("working", 15000.0, nudged2) == "skip"
    assert rotate.rotation_action("blocked", 0.0, False) == "skip"
    assert rotate.rotation_action("blocked", 0.0, False, force=True) == "rotate"
    assert rotate.rotation_action("working", 0.0, False, force=True) == "skip"

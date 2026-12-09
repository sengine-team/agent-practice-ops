from __future__ import annotations

from typing import TYPE_CHECKING

from agent_ops import context_usage, prompt_snapshot, prompts, rotate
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

    def fake_quota(_argv: object) -> CommandResult:
        return CommandResult(0, '{"kind": "grok", "model": "grok-4"}', "")

    kind3, args3 = prompts.pick_oversee_host(
        "route", None, quota_runner=fake_quota, use_quota=True
    )
    assert kind3 == "grok"
    assert args3 == ("--model", "grok-4")


def test_rotation_action_2h_idle_4h_nudge_context_and_handoff(tmp_path: Path) -> None:
    s = rotate.RotationState
    rotate.record_session_start("ovr:ap", "wH2:p1", now=1000.0, state_dir=tmp_path)
    age_1h, nudged = rotate.session_info("ovr:ap", now=4600.0, state_dir=tmp_path)
    assert age_1h == 3600.0
    assert not nudged
    assert rotate.rotation_action(s("idle", age_1h, nudged)) == "skip"
    assert rotate.rotation_action(s("idle", 7200.0, False)) == "rotate"
    assert rotate.rotation_action(s("idle", 7200.0, False, is_division=True)) == "sleep"
    assert (
        rotate.rotation_action(
            s("idle", 7200.0, False, handoff_ready=True, is_division=True)
        )
        == "rotate"
    )
    assert rotate.rotation_action(s("working", 7200.0, False)) == "skip"
    assert rotate.rotation_action(s("working", 14400.0, False)) == "nudge"
    rotate.mark_nudged("ovr:ap", now=15400.0, state_dir=tmp_path)
    _, nudged2 = rotate.session_info("ovr:ap", now=16000.0, state_dir=tmp_path)
    assert nudged2
    assert rotate.rotation_action(s("working", 15000.0, nudged2)) == "skip"
    assert rotate.rotation_action(s("blocked", 0.0, False)) == "skip"
    assert rotate.rotation_action(s("blocked", 0.0, False), force=True) == "rotate"
    assert rotate.rotation_action(s("working", 0.0, False), force=True) == "skip"
    assert (
        rotate.rotation_action(s("idle", 60.0, False, handoff_ready=True)) == "rotate"
    )
    assert (
        rotate.rotation_action(s("working", 600.0, False, context_tokens=160_000))
        == "nudge"
    )
    assert (
        rotate.rotation_action(s("idle", 600.0, False, context_tokens=160_000))
        == "nudge"
    )
    assert (
        rotate.rotation_action(s("working", 600.0, True, context_tokens=160_000))
        == "skip"
    )


def test_parse_latest_context_tokens_all_four_hosts(tmp_path: Path) -> None:
    # agy
    assert (
        context_usage.parse_latest_context_tokens(
            '{"input_tokens":3525,"cache_read_tokens":355964,"output_tokens":603}\n'
        )
        == 359489
    )
    # grok
    assert (
        context_usage.parse_latest_context_tokens('{"totalTokens":166978}\n') == 166978
    )
    # claude
    assert (
        context_usage.parse_latest_context_tokens(
            '{"usage":{"input_tokens":1200,"cache_read_input_tokens":80000,"cache_creation_input_tokens":500}}\n'
        )
        == 81700
    )
    # codex
    assert (
        context_usage.parse_latest_context_tokens(
            '{"info":{"last_token_usage":{"input_tokens":142000}}}\n'
        )
        == 142000
    )
    # end-to-end read_context_tokens via transcripts/<key>.path
    tfile = tmp_path / "grok-updates.jsonl"
    _ = tfile.write_text('{"totalTokens":175000}\n', encoding="utf-8")
    ptr = tmp_path / "transcripts" / "sys.path"
    ptr.parent.mkdir(parents=True)
    _ = ptr.write_text(str(tfile) + "\n", encoding="utf-8")
    assert context_usage.read_context_tokens("sys", state_dir=tmp_path) == 175000


def test_render_oversee_prompt_embeds_deterministic_snapshot(tmp_path: Path) -> None:
    briefs_dir = tmp_path / "briefs"
    briefs_dir.mkdir()
    _ = (briefs_dir / "sys.json").write_text(
        '[{"id": "b1", "division": "sys", "title": "Fix timer", "resolved": null}, '
        '{"id": "b2", "division": "sys", "title": "Old", "resolved": 100.0}]\n',
        encoding="utf-8",
    )
    handoffs_dir = tmp_path / "handoffs"
    handoffs_dir.mkdir()
    _ = (handoffs_dir / "sys.json").write_text(
        '[{"id": "h-1", "division": "sys", "title": "Check units", "delivered": null, "done": null}, '
        '{"id": "h-2", "division": "sys", "title": "Done one", "delivered": 10.0, "done": 20.0}]\n',
        encoding="utf-8",
    )
    rendered = prompt_snapshot.render_oversee_prompt(
        "ovr-sys", "Base brief", division_name="sys", state_dir=tmp_path
    )
    assert "## Startup Snapshot" in rendered
    assert "Open briefs: 1 (Fix timer)" in rendered
    assert "Pending handoffs: 1 (h-1: Check units)" in rendered

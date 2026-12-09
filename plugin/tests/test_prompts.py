from __future__ import annotations

import json
from typing import TYPE_CHECKING

from agent_ops import context_usage, divisions, prompt_snapshot, prompts, rotate
from agent_ops.commands import CommandResult

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path


def test_write_prompt_and_pointer(tmp_path: Path) -> None:
    path = prompts.write_prompt("ap:ovr / test", "Line 1\nLine 2  ", state_dir=tmp_path)
    assert path == tmp_path / "prompts" / "ap-ovr-test.md"
    assert path.read_text(encoding="utf-8") == "Line 1\nLine 2\n"
    assert prompts.prompt_pointer(path) == f"Read {path} and follow it."


def test_pick_oversee_host_defaults_to_hydrogen_and_uses_quota() -> None:
    assert prompts.pick_oversee_host("oversee", "agy") == (
        "agy",
        ("--model", prompts.OVERSEE_AGY_MODEL),
    )
    assert prompts.pick_oversee_host("route", "agy") == (
        "agy",
        ("--model", prompts.DIVISION_AGY_MODEL),
    )

    def fake_quota(_argv: object) -> CommandResult:
        return CommandResult(0, '{"kind": "grok", "model": "grok-4"}', "")

    got = prompts.pick_oversee_host(
        "route", None, quota_runner=fake_quota, use_quota=True
    )
    assert got == ("grok", ("--model", "grok-4"))


def test_rotation_action_2h_idle_4h_nudge_context_and_handoff(tmp_path: Path) -> None:
    s, act = rotate.RotationState, rotate.rotation_action
    rotate.record_session_start("ap:ovr", "wH2:p1", now=1000.0, state_dir=tmp_path)
    age_1h, nudged = rotate.session_info("ap:ovr", now=4600.0, state_dir=tmp_path)
    assert (age_1h, nudged) == (3600.0, False)
    assert act(s("idle", age_1h, nudged)) == "skip"
    assert act(s("idle", 7200.0, False)) == "rotate"
    assert act(s("idle", 7200.0, False, is_division=True)) == "sleep"
    assert (
        act(s("idle", 7200.0, False, handoff_ready=True, is_division=True)) == "rotate"
    )
    assert act(s("working", 7200.0, False)) == "skip"
    assert act(s("working", 14400.0, False)) == "nudge"
    rotate.mark_nudged("ap:ovr", now=15400.0, state_dir=tmp_path)
    _, nudged2 = rotate.session_info("ap:ovr", now=16000.0, state_dir=tmp_path)
    assert (nudged2, act(s("working", 15000.0, nudged2))) == (True, "skip")
    assert act(s("blocked", 0.0, False)) == "skip"
    assert act(s("blocked", 0.0, False), force=True) == "rotate"
    assert act(s("working", 0.0, False), force=True) == "skip"
    assert act(s("idle", 60.0, False, handoff_ready=True)) == "rotate"
    assert act(s("working", 600.0, False, context_tokens=160_000)) == "nudge"
    assert act(s("idle", 600.0, False, context_tokens=160_000)) == "nudge"
    assert act(s("working", 600.0, True, context_tokens=160_000)) == "skip"


def test_parse_latest_context_tokens_all_four_hosts(tmp_path: Path) -> None:
    p = context_usage.parse_latest_context_tokens
    samples = (
        (
            '{"input_tokens":3525,"cache_read_tokens":355964,"output_tokens":603}\n',
            359489,
        ),
        ('{"totalTokens":166978}\n', 166978),
        (
            '{"usage":{"input_tokens":1200,"cache_read_input_tokens":80000,"cache_creation_input_tokens":500}}\n',
            81700,
        ),
        ('{"info":{"last_token_usage":{"input_tokens":142000}}}\n', 142000),
    )
    for line, want in samples:
        assert p(line) == want
    tfile = tmp_path / "grok-updates.jsonl"
    _ = tfile.write_text('{"totalTokens":175000}\n', encoding="utf-8")
    ptr = tmp_path / "transcripts/sys.path"
    ptr.parent.mkdir(parents=True)
    _ = ptr.write_text(f"{tfile}\n", encoding="utf-8")
    assert context_usage.read_context_tokens("sys", state_dir=tmp_path) == 175000


def test_render_oversee_prompt_embeds_deterministic_snapshot(tmp_path: Path) -> None:
    b = '[{"id":"b1","division":"sys","title":"Fix timer","resolved":null},{"id":"b2","division":"sys","title":"Old","resolved":100.0}]\n'
    h = '[{"id":"h-1","division":"sys","title":"Check units","delivered":null,"done":null},{"id":"h-2","division":"sys","title":"Done","delivered":10.0,"done":20.0}]\n'
    for folder, body in (("briefs", b), ("handoffs", h)):
        (tmp_path / folder).mkdir()
        _ = (tmp_path / folder / "sys.json").write_text(body, encoding="utf-8")
    out = prompt_snapshot.render_oversee_prompt(
        "ovr-sys", "Base brief", division_name="sys", state_dir=tmp_path
    )
    for needle in (
        "## Startup Snapshot",
        "Open briefs: 1 (Fix timer)",
        "Pending handoffs: 1 (h-1: Check units)",
    ):
        assert needle in out


def test_run_rotation_prunes_stale_and_bare_shell_tabs_on_live_division() -> None:
    calls: list[list[str]] = []
    specs = (
        ("wH2:p6", "wH2:t6", "unknown", False, "ap:ovr"),
        ("wH2:p5", "wH2:t5", "unknown", False, "agent-practice-ops"),
        ("wH2:p7", "wH2:t7", "working", False, "ap:ovr"),
        ("wH2:p8", "wH2:t8", "unknown", True, "ap:ovr"),
        ("wH2:p9", "wH2:t9", "unknown", False, "int:pair"),
    )
    ws = [{"workspace_id": "wH2", "label": "ap:ovr", "agent_status": "working"}]
    ag = [{"workspace_id": "wH2", "pane_id": "wH2:p7", "name": "ovr-ap"}]
    panes = [
        {
            "workspace_id": "wH2",
            "pane_id": p,
            "tab_id": t,
            "agent_status": s,
            "focused": f,
        }
        for p, t, s, f, _ in specs
    ]
    data: dict[tuple[str, ...], object] = {
        ("workspace", "list"): {"workspaces": ws},
        ("pane", "list"): {"panes": panes},
        ("tab", "list"): {
            "tabs": [{"tab_id": t, "label": lbl} for _, t, _, _, lbl in specs]
        },
        ("agent", "list"): {"agents": ag},
    }

    def runner(args: Sequence[str]) -> CommandResult:
        calls.append(list(args))
        out = json.dumps({"result": data.get(tuple(args[:2]), {})})
        return CommandResult(0, out, "")

    divs = divisions.parse_divisions({"agent-practice": {"short": "ap"}})
    lines = rotate.run_rotation(
        runner, divs, "ap", force=False, relaunch=lambda _d, _w: ("agy", "x")
    )
    assert lines == ["skipped ap:ovr (working; pruned 2 stale)"]
    assert all(["pane", "close", p] in calls for p in ("wH2:p6", "wH2:p5"))
    assert all(
        ["pane", "close", p] not in calls for p in ("wH2:p7", "wH2:p8", "wH2:p9")
    )

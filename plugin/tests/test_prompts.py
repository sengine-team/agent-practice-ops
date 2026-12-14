from __future__ import annotations

import json
import os
import stat
import subprocess
import time
from typing import TYPE_CHECKING

import pytest
from agent_ops import (
    context_usage,
    divisions,
    prompt_snapshot,
    prompts,
    quota_select,
    rotate,
    rotate_policy,
)
from agent_ops.commands import PEER_SSH, CommandResult

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from agent_ops.commands import Runner


def _ws_runner(
    status: str,
    raw_specs: str,
    agents: list[dict[str, str]] | None = None,
    calls: list[list[str]] | None = None,
) -> Runner:
    rows = [tok.split("/") for tok in raw_specs.split()]
    ws = [{"workspace_id": "wH2", "label": "ap:ovr", "agent_status": status}]
    keys = ("workspace_id", "pane_id", "tab_id", "agent_status", "focused")
    ps = [
        dict(zip(keys, ("wH2", p, t, s, f == "1"), strict=True))
        for p, t, s, f, _ in rows
    ]
    ts = [{"tab_id": t, "label": lbl} for _, t, _, _, lbl in rows]
    data: dict[tuple[str, ...], object] = {
        ("workspace", "list"): {"workspaces": ws},
        ("pane", "list"): {"panes": ps},
        ("tab", "list"): {"tabs": ts},
        ("agent", "list"): {"agents": agents or []},
    }

    def run(args: Sequence[str]) -> CommandResult:
        if calls is not None:
            calls.append(list(args))
        out = json.dumps({"result": data.get(tuple(args[:2]), {})})
        return CommandResult(0, out, "")

    return run


def test_write_prompt_and_pick_oversee_host(tmp_path: Path) -> None:
    path = prompts.write_prompt("ap:ovr / test", "Line 1\nLine 2  ", state_dir=tmp_path)
    assert path == tmp_path / "prompts" / "ap-ovr-test.md"
    assert path.read_text("utf-8") == "Line 1\nLine 2\n"
    assert prompts.prompt_pointer(path) == f"Read {path} and follow it."
    p = prompts.pick_oversee_host
    assert p("oversee", "agy") == ("agy", ("--model", prompts.OVERSEE_AGY_MODEL))
    assert p("route", "agy") == ("agy", ("--model", prompts.DIVISION_AGY_MODEL))

    def q(_a: object) -> CommandResult:
        return CommandResult(0, '{"kind": "grok", "model": "grok-4"}', "")

    assert p("route", None, quota_runner=q) == ("grok", ("--model", "grok-4"))


def test_rotation_action_2h_idle_4h_nudge_context_and_handoff(tmp_path: Path) -> None:
    s, act = rotate_policy.RotationState, rotate_policy.rotation_action
    rotate.record_session_start("ap:ovr", "wH2:p1", now=1000.0, state_dir=tmp_path)
    age, nudged = rotate.session_info("ap:ovr", now=4600.0, state_dir=tmp_path)
    assert (age, nudged) == (3600.0, False)
    two_h = rotate_policy.IDLE_ROTATE_SECONDS
    cases = (
        (s("idle", age, nudged), False, "skip"),
        (s("idle", two_h, False, idle_s=two_h), False, "rotate"),
        (s("idle", two_h, False, is_division=True, idle_s=two_h), False, "sleep"),
        (s("idle", two_h, False, True, 0, True, idle_s=two_h), False, "rotate"),
        (
            s("idle", two_h, False, is_division=True, idle_s=two_h, busy=True),
            False,
            "nudge",
        ),
        (
            s("idle", two_h, True, is_division=True, idle_s=two_h, busy=True),
            False,
            "hold",
        ),
        (s("idle", 60.0, False, True, idle_s=two_h, busy=True), False, "skip"),
        (s("idle", two_h, True, True, busy=True), False, "rotate"),
        (s("idle", two_h, False, True, busy=True), False, "skip"),
        (s("idle", 60.0, False, True, busy=True), True, "rotate"),
        (s("idle", 60.0, False, busy=True), True, "hold"),
        (s("working", 7200.0, False), False, "skip"),
        (s("working", 14400.0, False), False, "nudge"),
        (s("blocked", 0.0, False), False, "skip"),
        (s("blocked", 0.0, False), True, "rotate"),
        (s("working", 0.0, False), True, "skip"),
        (s("working", 600.0, False, False, 160_000), False, "nudge"),
        (s("idle", 600.0, False, False, 160_000), False, "nudge"),
        (s("working", 600.0, True, False, 160_000), False, "skip"),
    )
    assert all(act(st, force=f) == want for st, f, want in cases)
    rotate.mark_nudged("ap:ovr", now=15400.0, state_dir=tmp_path)
    _, n2 = rotate.session_info("ap:ovr", now=16000.0, state_dir=tmp_path)
    assert (n2, act(s("working", 15000.0, n2))) == (True, "skip")


@pytest.mark.parametrize("status", ["idle", "done"])
def test_context_nudged_leader_rotates_with_handoff_before_two_hours(
    status: str,
) -> None:
    state = rotate_policy.RotationState(
        status=status,
        age_s=600,
        nudged=True,
        handoff_ready=True,
        context_tokens=rotate_policy.CONTEXT_NUDGE_TOKENS,
        busy=True,
    )

    assert rotate_policy.rotation_action(state) == "rotate"


def test_parse_latest_context_tokens_and_xdg_state_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    p = context_usage.parse_latest_context_tokens
    s1 = '{"input_tokens":3525,"cache_read_tokens":355964,"output_tokens":603}\n'
    s2 = '{"totalTokens":166978}\n'
    s3 = '{"usage":{"input_tokens":1200,"cache_read_input_tokens":80000,"cache_creation_input_tokens":500}}\n'
    s4 = '{"info":{"last_token_usage":{"input_tokens":142000}}}\n'
    assert [p(x) for x in (s1, s2, s3, s4)] == [359489, 166978, 81700, 142000]
    xdg, tfile = tmp_path / "xdg", tmp_path / "g.jsonl"
    monkeypatch.setenv("XDG_STATE_HOME", str(xdg))
    monkeypatch.delenv("AGENT_OPS_STATE_DIR", raising=False)
    _ = tfile.write_text('{"totalTokens":175000}\n', "utf-8")
    env = {"AGENT_RUNS_MODE": "route", "XDG_STATE_HOME": str(xdg)}
    payload = {"transcript_path": str(tfile)}
    context_usage.note_route_transcript("agy", "Stop", env, payload)
    assert prompts.state_root() == xdg / "agent-ops"
    assert context_usage.read_context_tokens("oversee") == 175000
    monkeypatch.setenv("AGENT_OPS_STATE_DIR", str(tmp_path / "ov"))
    assert prompts.state_root() == tmp_path / "ov"


def test_render_oversee_prompt_snapshot(tmp_path: Path) -> None:
    b = '[{"id":"b1","division":"sys","title":"Info","severity":"info","resolved":null},{"id":"b2","division":"sys","title":"Choice","severity":"decision","resolved":null},{"id":"b3","division":"sys","title":"Broken","severity":"blocker","resolved":null},{"id":"b4","division":"sys","title":"Old","severity":"blocker","resolved":100.0}]\n'
    h = '[{"id":"h-1","division":"sys","title":"T1","done":null},{"id":"h-2","division":"sys","title":"T2","done":null},{"id":"h-3","division":"sys","title":"T3","done":null},{"id":"h-4","division":"sys","title":"T4","done":null},{"id":"h-5","division":"sys","title":"T5","done":null},{"id":"h-6","division":"sys","title":"T6","done":null},{"id":"h-done","division":"sys","title":"Done","done":20.0}]\n'
    for folder, body in (("briefs", b), ("handoffs", h)):
        (tmp_path / folder).mkdir()
        _ = (tmp_path / folder / "sys.json").write_text(body, "utf-8")
    out = prompt_snapshot.render_oversee_prompt(
        "ovr-sys", "Base", division_name="sys", state_dir=tmp_path
    )
    wb = "Open briefs: 3 ([blocker] Broken; [decision] Choice; [info] Info)"
    wh = "Pending handoffs: 6 (h-1: T1; h-2: T2; h-3: T3; h-4: T4; h-5: T5; +1 more)"
    assert all(n in out for n in ("## Startup Snapshot", wb, wh))


def test_handoff_ready_rotation_archive_and_stale_pruning() -> None:
    now = time.time()
    started = now - rotate_policy.HARD_NUDGE_SECONDS
    rotate.record_session_start("ap:ovr", "wH2:p7", now=started)
    rotate.mark_nudged("ap:ovr")
    hp = prompts.handoff_path("ovr-ap")
    hp.parent.mkdir(parents=True, exist_ok=True)
    _ = hp.write_text(" \n", "utf-8")
    assert prompts.handoff_ready("ovr-ap", started) is False
    _ = hp.write_text("stale", "utf-8")
    os.utime(hp, (started - 60.0, started - 60.0))
    assert prompts.handoff_ready("ovr-ap", started) is False
    os.utime(hp, (now - 10.0, now - 10.0))
    assert prompts.handoff_ready("ovr-ap", started) is True
    divs = divisions.parse_divisions({"agent-practice": {"short": "ap"}})
    run_idle = _ws_runner("idle", "wH2:p7/wH2:t7/idle/0/ap:ovr")
    rr = rotate.run_rotation

    def rel(
        _d: object, _w: object, _k: object, _requested_kind: str
    ) -> tuple[str, str]:
        _ = prompts.archive_handoff("ovr-ap")
        rotate.record_session_start("ap:ovr", "wH2:p8")
        return ("agy", "wH2:p8")

    assert rr(run_idle, divs, "ap", force=False, relaunch=rel) == [
        "rotated ap:ovr -> agy (wH2:p8)"
    ]
    arch = list((hp.parent / "archive").glob("handoff-ovr-ap-*.md"))
    assert (hp.exists(), len(arch)) == (False, 1)
    assert rr(run_idle, divs, "ap", force=False, relaunch=rel) == [
        "skipped ap:ovr (idle)"
    ]
    calls: list[list[str]] = []
    specs = "wH2:p6/wH2:t6/unknown/0/ap:ovr wH2:p5/wH2:t5/unknown/0/agent-practice-ops wH2:p7/wH2:t7/working/0/ap:ovr wH2:p8/wH2:t8/unknown/1/ap:ovr wH2:p9/wH2:t9/unknown/0/int:pair"
    ag = [{"workspace_id": "wH2", "pane_id": "wH2:p7", "name": "ovr-ap"}]
    out = rr(
        _ws_runner("working", specs, ag, calls), divs, "ap", force=False, relaunch=rel
    )
    assert out == ["skipped ap:ovr (working; pruned 2 stale)"]
    assert all(["pane", "close", p] in calls for p in ("wH2:p6", "wH2:p5"))
    assert all(
        ["pane", "close", p] not in calls for p in ("wH2:p7", "wH2:p8", "wH2:p9")
    )


def _hint_run(stderr: str, calls: list[list[str]]) -> Runner:
    def run(argv: Sequence[str]) -> CommandResult:
        calls.append(list(argv))
        if "--strength" in argv or "--effort" in argv:
            return CommandResult(2, "", stderr)
        body = json.dumps({"kind": "grok", "model": "grok-4.7", "effort": "high"})
        return CommandResult(0, body, "")

    return run


@pytest.mark.parametrize(
    "stderr",
    [
        "error: unrecognized arguments: --strength frontier\n",
        "unknown option '--effort'\n",
    ],
)
def test_pick_retries_when_quota_select_rejects_strength(stderr: str) -> None:
    calls: list[list[str]] = []
    picked = quota_select.pick_via_quota(
        "build", quota_runner=_hint_run(stderr, calls), hints=("frontier", "xhigh")
    )
    assert calls[0][-4:] == ["--strength", "frontier", "--effort", "xhigh"]
    assert calls[1] == ["pick", "--task", "build"]
    assert picked is not None
    assert picked[0] == "grok"


def test_pick_keeps_strength_when_the_failure_is_not_an_unknown_flag() -> None:
    calls: list[list[str]] = []

    def run(argv: Sequence[str]) -> CommandResult:
        calls.append(list(argv))
        return CommandResult(3, "", "nobody qualified")

    picked = quota_select.pick_via_quota("build", quota_runner=run, hints=("fast", ""))
    assert picked is None
    assert calls == [["pick", "--task", "build", "--strength", "fast"]]


def test_pinned_kind_skips_quota_pick() -> None:
    def bomb(argv: Sequence[str]) -> CommandResult:
        raise AssertionError(list(argv))

    ctx = quota_select.SelectContext(
        "build", explicit_kind="grok", strength="frontier", quota_runner=bomb
    )
    assert quota_select.select_host(ctx)[0] == "grok"


def _fake_remote_ssh(
    local_root: Path, remote_root: Path, calls: list[list[str]]
) -> prompt_snapshot.StdinRunner:
    def run(argv: Sequence[str], data: bytes) -> CommandResult:
        calls.append(list(argv))
        cmd = argv[-1].replace(str(local_root), str(remote_root))
        done = subprocess.run(
            cmd, shell=True, input=data, check=False, capture_output=True
        )
        return CommandResult(
            done.returncode,
            done.stdout.decode("utf-8", errors="replace"),
            done.stderr.decode("utf-8", errors="replace"),
        )

    return run


@pytest.mark.remote_prompt
def test_sync_remote_prompt_creates_dir_mode_600_and_verifies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    local_root, remote_root = tmp_path / "local", tmp_path / "remote"
    body = "Task with 'quotes', `ticks`, and unicode \u2014 done.\n"
    saved = prompts.write_prompt("dispatch-d-1", body, state_dir=local_root)
    calls: list[list[str]] = []
    ssh = _fake_remote_ssh(local_root, remote_root, calls)
    assert not (remote_root / "prompts").exists()
    assert prompts.sync_remote_prompt("desk-a", "desk-a.example", saved, ssh=ssh) == ""
    remote_file = remote_root / "prompts" / "dispatch-d-1.md"
    assert remote_file.read_text("utf-8") == body
    assert stat.S_IMODE(remote_file.lstat().st_mode) == 0o600
    assert calls[0][:5] == [
        "-o",
        "BatchMode=yes",
        "-o",
        "ConnectTimeout=5",
        "desk-a.example",
    ]
    assert "Task with" not in " ".join(calls[0])
    seen: list[tuple[list[str], object]] = []
    real_run = subprocess.run

    def fake_run(
        argv: Sequence[str], **kw: object
    ) -> subprocess.CompletedProcess[bytes]:
        seen.append((list(argv), kw.get("input")))
        cmd = argv[-1].replace(str(local_root), str(remote_root))
        data = kw.get("input")
        assert isinstance(data, bytes)
        return real_run(cmd, shell=True, input=data, check=False, capture_output=True)

    monkeypatch.setattr(prompt_snapshot.subprocess, "run", fake_run)
    assert prompts.sync_remote_prompt("desk-a", "desk-a.example", saved) == ""
    assert seen[0][0][0] == PEER_SSH
    assert seen[0][1] == body.encode("utf-8")


@pytest.mark.remote_prompt
def test_sync_remote_prompt_rejects_failures_missing_file_and_symlinks(
    tmp_path: Path,
) -> None:
    local_root, remote_root = tmp_path / "local", tmp_path / "remote"
    saved = prompts.write_prompt("dispatch-d-2", "Body", state_dir=local_root)
    assert "no ssh_host" in prompts.sync_remote_prompt("desk-a", "", saved)

    def fail_ssh(_a: Sequence[str], _d: bytes) -> CommandResult:
        return CommandResult(255, "", "peer-ssh: no master")

    def noop_ssh(_a: Sequence[str], _d: bytes) -> CommandResult:
        return CommandResult(0, "", "")

    assert "peer-ssh: no master" in prompts.sync_remote_prompt(
        "desk-a", "desk-a.example", saved, ssh=fail_ssh
    )
    assert "verification failed" in prompts.sync_remote_prompt(
        "desk-a", "desk-a.example", saved, ssh=noop_ssh
    )
    (remote_root / "prompts").mkdir(parents=True)
    (remote_root / "prompts" / "dispatch-d-2.md").symlink_to(tmp_path / "elsewhere")
    assert prompts.sync_remote_prompt(
        "desk-a",
        "desk-a.example",
        saved,
        ssh=_fake_remote_ssh(local_root, remote_root, []),
    )

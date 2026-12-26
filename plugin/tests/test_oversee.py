"""Tests for the singleton oversee Herdr workspace manager."""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from agent_ops import divisions, oversee
from agent_ops.commands import CommandResult, Runner

if TYPE_CHECKING:
    from collections.abc import Sequence


def _fake_runner(
    responses: dict[tuple[str, ...], str], calls: list[list[str]]
) -> Runner:
    def run(args: Sequence[str]) -> CommandResult:
        cmd = list(args)
        calls.append(cmd)
        hit = (v for k, v in responses.items() if tuple(cmd[: len(k)]) == k)
        return CommandResult(0, next(hit, "{}"), "")

    return run


def _res(**payload: object) -> str:
    return json.dumps({"result": payload})


def _run_ensure(
    opts: oversee.OverseeOptions,
    rep: dict[tuple[str, ...], str],
    env: dict[str, str] | None = None,
) -> tuple[oversee.OverseeResult, list[list[str]], list[tuple[str, str]]]:
    calls: list[list[str]] = []
    moved: list[tuple[str, str]] = []
    sock_env = {"HERDR_SOCKET_PATH": "/tmp/herdr.sock"} if env is None else env
    res = oversee.ensure_oversee(
        opts,
        environ=sock_env,
        runner=_fake_runner(rep, calls),
        move_fn=lambda ws, sock: moved.append((ws, sock)),
    )
    return res, calls, moved


def test_ensure_oversee_starts_workspace_at_top_with_agy_neon() -> None:
    from agent_ops import prompts

    hp = prompts.handoff_path("oversee")
    hp.parent.mkdir(parents=True, exist_ok=True)
    _ = hp.write_text("Continue open task\n", encoding="utf-8")
    ws, rp = (
        [{"workspace_id": "w1", "label": "other"}],
        {"workspace_id": "wOV", "pane_id": "wOV:p1"},
    )
    rep = {
        ("workspace", "list"): _res(workspaces=ws),
        ("agent", "list"): _res(agents=[]),
        ("workspace", "create"): _res(root_pane=rp),
    }
    res, calls, moved = _run_ensure(oversee.OverseeOptions(cwd="/tmp/projects"), rep)
    assert (res, moved) == (
        oversee.OverseeResult("started", "wOV", "wOV:p1", True),
        [("wOV", "/tmp/herdr.sock")],
    )
    sc = next(c for c in calls if c[:2] == ["agent", "start"])
    assert " ".join(sc[:8]) == "agent start oversee --kind agy --pane wOV:p1 --"
    want = {"--model", "gemini-4-neon-low", "--dangerously-skip-permissions"}
    assert want <= set(sc)
    perms = json.loads(sc[sc.index("--settings") + 1])["permissions"]
    deny = ("gh release", "git push --force", "rm -rf ~")
    assert (
        "command(agent-ops)" in perms["allow"],
        all(f"command({p})" in perms["deny"] for p in deny),
    ) == (True, True)
    assert any(c[:2] == ["agent", "prompt"] for c in calls)
    body = (prompts.prompts_dir() / "oversee.md").read_text("utf-8")
    arch = list((hp.parent / "archive").glob("handoff-oversee-*.md"))
    assert ("Continue open task" in body, hp.exists(), len(arch)) == (True, False, 1)


def test_ensure_oversee_keeps_singleton_and_moves_back_to_top() -> None:
    ws = [
        {"workspace_id": "w1", "label": "other"},
        {"workspace_id": "wOV", "label": "oversee"},
    ]
    ag = [{"name": "oversee", "workspace_id": "wOV", "pane_id": "wOV:p1"}]
    rep = {
        ("workspace", "list"): _res(workspaces=ws),
        ("agent", "list"): _res(agents=ag),
        ("status", "server"): json.dumps({"socket": "/tmp/s.sock"}),
    }
    res, calls, moved = _run_ensure(oversee.OverseeOptions(focus=True), rep, env={})
    assert res == oversee.OverseeResult("running", "wOV", "wOV:p1", True)
    assert moved == [("wOV", "/tmp/s.sock")]
    assert not any(c[:2] == ["agent", "start"] for c in calls)
    assert ["workspace", "focus", "wOV"] in calls


def test_ensure_oversee_restarts_closed_agent_in_existing_workspace() -> None:
    ws = [
        {"workspace_id": "w1", "label": "other"},
        {"workspace_id": "wOV", "label": "oversee"},
    ]
    ps = [
        {"workspace_id": "wOV", "pane_id": "wOV:p1", "tab_id": "wOV:t1"},
        {"workspace_id": "wOV", "pane_id": "wOV:p9", "tab_id": "wOV:t9"},
    ]
    ts = [
        {"workspace_id": "wOV", "tab_id": "wOV:t1", "label": "oversee"},
        {"workspace_id": "wOV", "tab_id": "wOV:t9", "label": "int:pair"},
    ]
    rep = {
        ("workspace", "list"): _res(workspaces=ws),
        ("agent", "list"): _res(agents=[]),
        ("pane", "list"): _res(panes=ps),
        ("tab", "list"): _res(tabs=ts),
        ("tab", "create"): _res(root_pane={"pane_id": "wOV:p2"}),
    }
    opts = oversee.OverseeOptions(kind="codex", cwd="/tmp/projects")
    res, calls, moved = _run_ensure(opts, rep)
    assert res == oversee.OverseeResult("restarted", "wOV", "wOV:p2", True)
    assert moved == [("wOV", "/tmp/herdr.sock")]
    assert any(c[:2] == ["tab", "create"] for c in calls)
    assert ["pane", "close", "wOV:p1"] in calls
    assert ["pane", "close", "wOV:p9"] not in calls
    assert {"--no-daemon", "--yolo"} <= set(
        next(c for c in calls if c[:2] == ["agent", "start"])
    )


def test_ensure_oversee_top_only_moves_or_errors() -> None:
    ws = [{"workspace_id": "wOV", "label": "oversee"}]
    rep = {("workspace", "list"): _res(workspaces=ws)}
    res, _, moved = _run_ensure(oversee.OverseeOptions(top_only=True), rep)
    assert (res, moved) == (oversee.OverseeResult("top", "wOV", None, False), [])
    empty = {("workspace", "list"): _res(workspaces=[])}
    with pytest.raises(oversee.OverseeError, match="No oversee workspace"):
        _ = _run_ensure(oversee.OverseeOptions(top_only=True), empty, env={})


def test_ensure_oversee_lock_prevents_concurrent_duplicate_launch() -> None:
    from agent_ops import divisions

    divs = divisions.parse_divisions({"agent-practice": {"short": "ap"}})
    in_start, release = threading.Event(), threading.Event()
    agents: list[dict[str, str]] = []
    start_count = 0
    ws_ap = [{"workspace_id": "wAP", "label": "ap:ovr"}]
    rp_ap = {"workspace_id": "wAP", "pane_id": "wAP:p2"}
    static = {
        ("workspace", "list"): CommandResult(0, _res(workspaces=ws_ap), ""),
        ("tab", "create"): CommandResult(0, _res(root_pane=rp_ap), ""),
    }

    def racing(args: Sequence[str]) -> CommandResult:
        nonlocal start_count
        head = tuple(args[:2])
        if head == ("agent", "list"):
            return CommandResult(0, _res(agents=list(agents)), "")
        if head == ("agent", "start"):
            start_count += 1
            in_start.set()
            assert release.wait(timeout=2.0)
            agents.append({"name": "ovr-ap", **rp_ap})
        return static.get(head, CommandResult(0, _res(), ""))

    results: list[oversee.OverseeResult] = []
    opts = oversee.OverseeOptions(division="ap", cwd="/tmp")

    def go() -> None:
        results.append(oversee.ensure_oversee(opts, runner=racing, configured=divs))

    t1, t2 = threading.Thread(target=go), threading.Thread(target=go)
    t1.start()
    assert in_start.wait(timeout=2.0)
    t2.start()
    release.set()
    t1.join(timeout=2.0)
    t2.join(timeout=2.0)
    acts = sorted(r.action for r in results)
    assert (start_count, acts) == (1, ["restarted", "running"])


def test_oversee_division_does_not_pin_top(tmp_path: Path) -> None:
    divs = divisions.parse_divisions({"scans": {"short": "pd", "cwd": str(tmp_path)}})
    calls: list[list[str]] = []
    moved: list[str] = []
    ws_rows: list[dict[str, str]] = []
    rp = {"workspace_id": "wPD", "pane_id": "wPD:p1"}

    def fake_herdr(args: Sequence[str]) -> CommandResult:
        calls.append(list(args))
        head = tuple(args[:2])
        if head == ("workspace", "list"):
            return CommandResult(0, _res(workspaces=ws_rows), "")
        if head == ("agent", "list"):
            return CommandResult(0, _res(agents=[]), "")
        if head in (("workspace", "create"), ("tab", "create")):
            return CommandResult(0, _res(root_pane=rp), "")
        return CommandResult(0, _res(), "")

    opts = oversee.OverseeOptions(division="pd", kind="agy", model="gemini-4-neon-low")
    res = oversee.ensure_oversee(
        opts,
        runner=fake_herdr,
        move_fn=lambda ws, _s: moved.append(ws),
        configured=divs,
    )
    assert (res.label, res.moved_to_top, moved) == ("pd:ovr", False, [])
    ws_create = next(c for c in calls if c[:2] == ["workspace", "create"])
    identity = {
        "AGENT_OPS_DIVISION=scans",
        "AGENT_RUNS_DIVISION=scans",
        "AGENT_RUNS_MODE=route",
    }
    assert {"--label", "pd:ovr", *identity} <= set(ws_create)
    start = next(c for c in calls if c[:2] == ["agent", "start"])
    assert start[start.index("--model") + 1] == "gemini-4-neon-low"
    ws_rows.append({"workspace_id": "wLEG", "label": "ovr:pd"})
    migrated = oversee.ensure_oversee(opts, runner=fake_herdr, configured=divs)
    assert (migrated.action, migrated.workspace_id) == ("restarted", "wLEG")
    assert ["workspace", "rename", "wLEG", "pd:ovr"] in calls
    tab_create = next(c for c in calls if c[:2] == ["tab", "create"])
    assert identity <= set(tab_create)
    starts = [c for c in calls if c[:2] == ["agent", "start"]]
    for launched in starts:
        settings = json.loads(launched[launched.index("--settings") + 1])["permissions"]
        assert {
            "--sandbox",
            "--add-dir",
            str(Path.home() / ".local/share/agent-practices"),
            str(Path.home() / ".local/state/agent-ops"),
        } <= set(launched)
        assert "command(agent-ops)" in settings["allow"]
        assert "command(git push --force)" in settings["deny"]


def _proc_info_runner(argv: list[str], pid: int = 4242) -> Runner:
    procs = [{"argv": argv, "pid": pid}, {"argv": ["python3", "mcp.py"], "pid": 7}]
    info = {"result": {"process_info": {"foreground_processes": procs}}}

    def run(args: Sequence[str]) -> CommandResult:
        assert list(args[:3]) == ["pane", "process-info", "--pane"]
        return CommandResult(0, json.dumps(info), "")

    return run


def _write_environ(root: Path, pid: int, env: dict[str, str]) -> None:
    d = root / str(pid)
    d.mkdir(parents=True)
    _ = (d / "environ").write_bytes(
        b"\0".join(f"{k}={v}".encode() for k, v in env.items()) + b"\0"
    )


@pytest.mark.parametrize(
    ("argv", "env", "degraded"),
    [
        (["/x/agy", "--conversation", "c1"], {"HERDR_PANE_ID": "w:p"}, True),
        (["/x/agy", "--settings", "{}"], {"AGENT_RUNS_MODE": "build"}, True),
        (["/x/agy", "--conversation", "c1"], {"AGENT_RUNS_MODE": "route"}, True),
        (["/x/agy", "--settings", "{}"], {"AGENT_RUNS_MODE": "route"}, False),
        (["/usr/bin/claude", "--resume"], {}, False),
    ],
)
def test_agy_leader_degraded_reads_argv_and_environ(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    argv: list[str],
    env: dict[str, str],
    *,
    degraded: bool,
) -> None:
    from agent_ops import oversee_target

    _write_environ(tmp_path, 4242, env)
    monkeypatch.setattr(oversee_target, "PROC_ROOT", tmp_path)
    runner = _proc_info_runner(argv)
    assert oversee_target.leader_degraded(runner, "w:p") is degraded


def test_agy_leader_degraded_needs_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agent_ops import oversee_target

    monkeypatch.setattr(oversee_target, "PROC_ROOT", tmp_path)
    flagged = ["/x/agy", "--settings", "{}"]
    assert not oversee_target.leader_degraded(_proc_info_runner(flagged), "w:p")

    def broken(_args: Sequence[str]) -> CommandResult:
        return CommandResult(1, "", "no pane")

    assert not oversee_target.leader_degraded(broken, "w:p")


def _agy_leader_herdr(
    status: str, argv: list[str], kind: str = "agy", visible: str = ""
) -> Runner:
    leader = {
        "name": "ovr-ap",
        "agent": kind,
        "agent_status": status,
        "state_change_seq": 5,
        "workspace_id": "wH2",
        "pane_id": "wH2:p7",
    }
    info = {"process_info": {"foreground_processes": [{"argv": argv, "pid": 4242}]}}
    data: dict[tuple[str, ...], object] = {
        ("workspace", "list"): {
            "workspaces": [
                {"workspace_id": "wH2", "label": "ap:ovr", "agent_status": status}
            ]
        },
        ("agent", "list"): {"agents": [leader]},
        ("pane", "process-info"): info,
        ("pane", "list"): {
            "panes": [{"workspace_id": "wH2", "pane_id": "wH2:p7", "tab_id": "t7"}]
        },
        ("tab", "list"): {"tabs": [{"tab_id": "t7", "label": "ap:ovr"}]},
    }

    def run(args: Sequence[str]) -> CommandResult:
        if tuple(args[:2]) == ("agent", "read"):
            return CommandResult(0, visible, "")
        return CommandResult(
            0, json.dumps({"result": data.get(tuple(args[:2]), {})}), ""
        )

    return run


@pytest.mark.parametrize(
    ("status", "argv", "expected"),
    [
        (
            "idle",
            ["/x/agy", "--conversation", "c1"],
            "rotated ap:ovr -> agy (wH2:p9) (agy launch flags missing)",
        ),
        ("working", ["/x/agy", "--conversation", "c1"], "skipped ap:ovr (working)"),
        ("idle", ["/x/agy", "--settings", "{}"], "skipped ap:ovr (idle)"),
    ],
)
def test_rotation_relaunches_resting_agy_leader_missing_flags(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    status: str,
    argv: list[str],
    expected: str,
) -> None:
    from agent_ops import oversee_target, rotate

    _write_environ(tmp_path, 4242, {"AGENT_RUNS_MODE": "route"})
    monkeypatch.setattr(oversee_target, "PROC_ROOT", tmp_path)
    divs = divisions.parse_divisions({"agent-practice": {"short": "ap"}})
    seen: list[str] = []

    def relaunch(_d: object, _w: object, kind: str, _r: object) -> tuple[str, str]:
        seen.append(kind)
        return kind, "wH2:p9"

    out = rotate.run_rotation(
        _agy_leader_herdr(status, argv), divs, "ap", rotate.Rotation(relaunch)
    )
    assert out == [expected]
    assert seen == (["agy"] if expected.startswith("rotated") else [])


_RESTORED_CODEX = [
    "/usr/lib/openai-codex/bin/codex",
    "-c",
    "check_for_update_on_startup=false",
    "resume",
    "00000000-0000-7000-8000-00000000002a",
]
_FRESH_CODEX = [
    "/usr/lib/openai-codex/bin/codex",
    "-c",
    "check_for_update_on_startup=false",
    "--no-daemon",
    "--yolo",
    "-m",
    "gpt-6.1-terra",
]
_ROUTE = {"AGENT_RUNS_MODE": "route", "AGENT_OPS_DIVISION": "agent-practice"}


@pytest.mark.parametrize(
    ("argv", "env", "degraded"),
    [
        (_RESTORED_CODEX, {"HERDR_PANE_ID": "w:p"}, True),
        (_RESTORED_CODEX, _ROUTE, True),
        (_FRESH_CODEX, {"AGENT_RUNS_MODE": "build"}, True),
        (_FRESH_CODEX, _ROUTE, False),
        ([*_FRESH_CODEX[:4], "--ask-for-approval", "never"], _ROUTE, False),
        (["/x/agy", "--conversation", "c1"], {}, False),
    ],
)
def test_codex_leader_degraded_reads_argv_and_environ(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    argv: list[str],
    env: dict[str, str],
    *,
    degraded: bool,
) -> None:
    from agent_ops import oversee_target

    _write_environ(tmp_path, 4242, env)
    monkeypatch.setattr(oversee_target, "PROC_ROOT", tmp_path)
    runner = _proc_info_runner(argv)
    assert oversee_target.leader_degraded(runner, "w:p", "codex") is degraded


def test_leader_degraded_ignores_unknown_kinds(tmp_path: Path) -> None:
    from agent_ops import oversee_target

    runner = _proc_info_runner(["/usr/bin/claude", "--resume"])
    assert not oversee_target.leader_degraded(runner, "w:p", "claude")


@pytest.mark.parametrize(
    ("status", "argv", "env", "expected"),
    [
        (
            "idle",
            _RESTORED_CODEX,
            {},
            "rotated ap:ovr -> codex (wH2:p9) (codex launch flags missing)",
        ),
        (
            "done",
            _FRESH_CODEX,
            {"AGENT_RUNS_MODE": "build"},
            "rotated ap:ovr -> codex (wH2:p9) (codex launch flags missing)",
        ),
        ("working", _RESTORED_CODEX, {}, "skipped ap:ovr (working)"),
        ("idle", _FRESH_CODEX, _ROUTE, "skipped ap:ovr (idle)"),
    ],
)
def test_rotation_relaunches_resting_codex_leader_missing_flags(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    status: str,
    argv: list[str],
    env: dict[str, str],
    expected: str,
) -> None:
    from agent_ops import oversee_target, rotate

    _write_environ(tmp_path, 4242, env)
    monkeypatch.setattr(oversee_target, "PROC_ROOT", tmp_path)
    divs = divisions.parse_divisions({"agent-practice": {"short": "ap"}})
    seen: list[str] = []

    def relaunch(_d: object, _w: object, kind: str, _r: object) -> tuple[str, str]:
        seen.append(kind)
        return kind, "wH2:p9"

    out = rotate.run_rotation(
        _agy_leader_herdr(status, argv, "codex"), divs, "ap", rotate.Rotation(relaunch)
    )
    assert out == [expected]
    assert seen == (["codex"] if expected.startswith("rotated") else [])


def test_rotation_leaves_paused_codex_leader_missing_flags(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agent_ops import leader_load, oversee_target, rotate

    _write_environ(tmp_path, 4242, {})
    monkeypatch.setattr(oversee_target, "PROC_ROOT", tmp_path)
    monkeypatch.setattr(leader_load, "division_paused", lambda _name: True)
    divs = divisions.parse_divisions({"agent-practice": {"short": "ap"}})

    def relaunch(*_a: object) -> tuple[str, str]:
        raise AssertionError("paused leader relaunched")

    out = rotate.run_rotation(
        _agy_leader_herdr("idle", _RESTORED_CODEX, "codex"),
        divs,
        "ap",
        rotate.Rotation(relaunch),
    )
    assert out == ["skipped ap:ovr (paused)"]


@pytest.mark.parametrize(
    ("status", "argv", "env", "expected"),
    [
        (
            "idle",
            ["/x/agy", "--conversation", "c1"],
            {},
            "resumed ap:ovr -> agy (wH2:p9) with launch flags (conversation c1)",
        ),
        (
            "done",
            ["/x/agy", "--settings", "{}", "--conversation", "c1"],
            {"AGENT_RUNS_MODE": "build"},
            "resumed ap:ovr -> agy (wH2:p9) with launch flags (conversation c1)",
        ),
        ("working", ["/x/agy", "--conversation", "c1"], {}, "skipped ap:ovr (working)"),
        (
            "idle",
            ["/x/agy", "--settings", "{}", "--conversation", "c1"],
            {"AGENT_RUNS_MODE": "route"},
            "skipped ap:ovr (idle)",
        ),
        (
            "idle",
            ["/x/agy"],
            {},
            "rotated ap:ovr -> agy (wH2:p9) (agy launch flags missing)",
        ),
    ],
)
def test_rotation_resumes_flagless_agy_leader_on_its_conversation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    status: str,
    argv: list[str],
    env: dict[str, str],
    expected: str,
) -> None:
    from agent_ops import oversee_target, rotate

    _write_environ(tmp_path, 4242, env)
    monkeypatch.setattr(oversee_target, "PROC_ROOT", tmp_path)
    divs = divisions.parse_divisions({"agent-practice": {"short": "ap"}})
    resumed: list[tuple[object, str, str]] = []
    fresh: list[str] = []

    def resume(div: str | None, ws: str, conversation: str) -> tuple[str, str]:
        resumed.append((div, ws, conversation))
        return "agy", "wH2:p9"

    def relaunch(_d: object, _w: object, kind: str, _r: object) -> tuple[str, str]:
        fresh.append(kind)
        return kind, "wH2:p9"

    out = rotate.run_rotation(
        _agy_leader_herdr(status, argv),
        divs,
        "ap",
        rotate.Rotation(relaunch, resume=resume),
    )
    assert out == [expected]
    assert resumed == ([("ap", "wH2", "c1")] if expected.startswith("resumed") else [])
    assert fresh == (["agy"] if expected.startswith("rotated") else [])


def test_resume_relaunch_keeps_conversation_flags_and_sends_no_brief() -> None:
    from agent_ops import oversee_herdr, rotate_herdr
    from agent_ops.oversee_target import division_target

    divs = divisions.parse_divisions({"agent-practice": {"short": "ap"}})
    target = division_target(divs["agent-practice"], divs)
    calls: list[list[str]] = []

    def herdr(args: Sequence[str]) -> CommandResult:
        cmd = list(args)
        calls.append(cmd)
        if cmd[:2] == ["agent", "read"]:
            return CommandResult(0, "Antigravity\n> ", "")
        if cmd[:2] == ["tab", "create"]:
            root = {"root_pane": {"workspace_id": "wH2", "pane_id": "wH2:p2"}}
            return CommandResult(0, json.dumps({"result": root}), "")
        return CommandResult(0, '{"result": {}}', "")

    spec = rotate_herdr.RelaunchSpec(
        "wH2",
        "/tmp",
        target,
        "agy",
        use_quota=False,
        permissions="bypass",
        previous_kind="agy",
        resume_conversation="c1",
    )
    kind, pane = oversee_herdr.relaunch_in_workspace(spec, herdr)
    start = next(c for c in calls if c[:2] == ["agent", "start"])
    native = start[start.index("--") + 1 :]
    assert (kind, pane) == ("agy", "wH2:p2")
    assert native[native.index("--conversation") + 1] == "c1"
    assert "--model" not in native
    assert "--settings" in native
    tab = next(c for c in calls if c[:2] == ["tab", "create"])
    assert "AGENT_RUNS_MODE=route" in tab
    assert not any(c[:2] == ["agent", "prompt"] for c in calls)


# Captured from a restored agy desk (data-eng:ovr, 2026-12-18).
_SAFETY_MODAL = """\
Reason: the auto-run safety check did not complete
Requesting permission for:
   herdr agent list | python3 -c "import json,sys; print(1)" &&
agent-ops status r-20261218-1317-a677 | tail -n 12

Run this command?
  1. Yes, run command
  2. Yes, and always allow in this conversation for commands that start with 'herdr'
> 3. Yes, and always allow for commands that start with 'herdr' (Persist to settings.json)
  4. No, cancel
"""
_MCP_PROMPT = """\
agent-knowledge_knowledge/knowledge_search

Allow calling this tool?
> 1. Yes, allow tool call
  4. No, deny tool call
"""
_QUOTE_THEN_OTHER_REASON = """\
Earlier: Reason: the auto-run safety check did not complete
Reason: the auto-run safety check did not complete
Reason: the command writes outside the workspace
Requesting permission for:
   rm -rf build

Run this command?
  1. Yes, run command
  4. No, cancel
"""
_FLAGLESS = ["/x/agy", "--conversation", "c1"]
_FLAGGED = ["/x/agy", "--settings", "{}", "--conversation", "c1"]


@pytest.mark.parametrize(
    ("argv", "env", "visible", "resumes"),
    [
        (_FLAGLESS, {}, _SAFETY_MODAL, True),
        (_FLAGLESS, {}, _MCP_PROMPT, False),
        (_FLAGLESS, {}, _SAFETY_MODAL + "\nThat prompt again, answered.\n> ", False),
        (_FLAGLESS, {}, _SAFETY_MODAL.replace("Run this command?", "Notes:"), False),
        (_FLAGLESS, {}, _QUOTE_THEN_OTHER_REASON, False),
        (_FLAGGED, {"AGENT_RUNS_MODE": "route"}, _SAFETY_MODAL, False),
        (["/x/agy"], {}, _SAFETY_MODAL, False),
    ],
    ids=[
        "safety-modal",
        "other-prompt",
        "quoted-above-composer",
        "other-question",
        "other-reason-below-quote",
        "launch-flags-present",
        "no-conversation",
    ],
)
def test_blocked_agy_leader_resumes_only_from_safety_check_modal(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    argv: list[str],
    env: dict[str, str],
    visible: str,
    *,
    resumes: bool,
) -> None:
    from agent_ops import oversee_target, rotate

    _write_environ(tmp_path, 4242, env)
    monkeypatch.setattr(oversee_target, "PROC_ROOT", tmp_path)
    divs = divisions.parse_divisions({"agent-practice": {"short": "ap"}})
    resumed: list[tuple[object, str, str]] = []
    keys: list[list[str]] = []
    base = _agy_leader_herdr("blocked", argv, visible=visible)

    def herdr(args: Sequence[str]) -> CommandResult:
        if list(args[:2]) in (["agent", "send-keys"], ["agent", "prompt"]):
            keys.append(list(args))
        return base(args)

    def resume(div: str | None, ws: str, conversation: str) -> tuple[str, str]:
        resumed.append((div, ws, conversation))
        return "agy", "wH2:p9"

    def relaunch(*_a: object) -> tuple[str, str]:
        raise AssertionError("blocked leader relaunched fresh")

    out = rotate.run_rotation(
        herdr, divs, "ap", rotate.Rotation(relaunch, resume=resume)
    )
    assert keys == []
    if resumes:
        assert resumed == [("ap", "wH2", "c1")]
        assert out == [
            "resumed ap:ovr -> agy (wH2:p9) with launch flags (conversation c1)"
        ]
    else:
        assert resumed == []
        assert out == ["skipped ap:ovr (blocked)"]


def test_owner_chat_opens_before_the_lead_tab() -> None:
    ws: list[dict[str, str]] = []
    calls: list[list[str]] = []

    def run(args: Sequence[str]) -> CommandResult:
        calls.append(list(args))
        rows = {
            ("workspace", "list"): _res(workspaces=ws),
            ("agent", "list"): _res(agents=[]),
            ("tab", "create"): _res(root_pane={"pane_id": "wOV:p3"}),
        }
        return CommandResult(0, rows.get(tuple(args[:2]), "{}"), "")

    def chat_hook(label: str) -> str:
        calls.append(["owner-chat", label])
        ws.append({"workspace_id": "wOV", "label": label})
        return ""

    opts = oversee.OverseeOptions(cwd="/tmp/projects", owner_chat=chat_hook)
    res = oversee.ensure_oversee(
        opts,
        environ={"HERDR_SOCKET_PATH": "/s"},
        runner=run,
        move_fn=lambda _w, _s: None,
    )
    assert (res.action, res.workspace_id, res.pane_id) == ("started", "wOV", "wOV:p3")
    heads = [c[:2] for c in calls]
    assert heads.index(["owner-chat", "oversee"]) < heads.index(["tab", "create"])
    assert ["workspace", "create"] not in heads
    live = [{"name": "oversee", "workspace_id": "wOV", "pane_id": "wOV:p3"}]
    hooked: list[str] = []
    rep = {
        ("workspace", "list"): _res(workspaces=ws),
        ("agent", "list"): _res(agents=live),
    }
    again = oversee.OverseeOptions(owner_chat=lambda label: hooked.append(label) or "")
    assert _run_ensure(again, rep)[0].action == "running"
    assert hooked == []


def test_open_owner_chat_skips_non_oversee_division_lead() -> None:
    from agent_ops import divisions, oversee_herdr, oversee_target

    div = divisions.Division(name="agent-practice", short="ap")
    target = oversee_target.division_target(div, {"agent-practice": div})
    hooked: list[str] = []
    calls: list[list[str]] = []

    def run(args: Sequence[str]) -> CommandResult:
        calls.append(list(args))
        return CommandResult(0, "{}", "")

    found = oversee_herdr.open_owner_chat(
        run, target, lambda label: hooked.append(label) or "", ("wA", 1)
    )
    assert found == ("wA", 1)
    assert hooked == []
    assert calls == []

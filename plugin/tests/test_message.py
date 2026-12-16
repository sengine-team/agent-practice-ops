"""Tests for agent-ops message routing, WalkyTalky fallback, and the PreToolUse guard."""

from __future__ import annotations

import io
import json
import os
import shutil
import stat
import sys
import threading
from typing import TYPE_CHECKING

import pytest
from agent_ops import briefs, cli, desk_handoffs, handoffs, hook
from agent_ops import message_receipts as rec
from agent_ops.message import DeliveryRequest
from agent_ops.message_delivery import SendOptions, send
from agent_ops.message_guard import deny_reason
from agent_ops.message_walky import match_rows

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

SUBJECT = "four word subject here"
BODY = "please continue the assigned worker task"
JSON_FIELDS = (
    "ok",
    "target",
    "kind",
    "route",
    "status",
    "retryable",
    "detail",
    "address",
    "wake_id",
    "brief_id",
    "refused_walkytalky",
)
HERDR_PROMPT_REASON = "Use agent-ops message instead of raw herdr agent prompt."
OVERSEE_WALKY_REASON = "Do not WalkyTalky oversee. Use agent-ops brief add or agent-ops message oversee --kind wake."
WORKER_ADDRESS = "herdr:w1:p2"
WORKER_PANE = "w1:p2"


WORKER_NAME = "worker-1"
MSG = ("message", WORKER_NAME, "--subject", SUBJECT, "--body", BODY, "--json")


def _chmod_exec(path: Path) -> None:
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


def _write_tool(path: Path, source: str) -> None:
    _ = path.write_text(source)
    _chmod_exec(path)


def install_fakes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    who: object,
    agents: list[dict[str, object]],
    agent: dict[str, object] | None = None,
) -> Path:
    """Put recording collie/herdr fakes first on PATH and return the log dir."""
    bindir = tmp_path / "fake-bin"
    bindir.mkdir()
    logdir = tmp_path / "fake-log"
    logdir.mkdir()
    who_path = logdir / "who.json"
    agents_path = logdir / "agents.json"
    agent_path = logdir / "agent.json"
    _ = who_path.write_text(json.dumps(who))
    _ = agents_path.write_text(json.dumps({"result": {"agents": agents}}))
    chosen = agent if agent is not None else (agents[0] if agents else {})
    _ = agent_path.write_text(json.dumps({"result": {"agent": chosen}}))
    _write_tool(
        bindir / "collie",
        "#!/usr/bin/env python3\n"
        "import json, os, sys\n"
        "from pathlib import Path\n"
        "log = Path(os.environ['FAKE_LOG'])\n"
        "args = sys.argv[1:]\n"
        "stdin = sys.stdin.read() if args[:2] == ['walky', 'send'] else ''\n"
        "record = {'argv': args, 'stdin': stdin}\n"
        "with (log / 'collie.jsonl').open('a', encoding='utf-8') as handle:\n"
        "    handle.write(json.dumps(record) + '\\n')\n"
        "if args[:3] == ['walky', 'who', '--all']:\n"
        "    sys.stdout.write((log / 'who.json').read_text(encoding='utf-8'))\n"
        "    raise SystemExit(0)\n"
        "if args[:2] == ['walky', 'send']:\n"
        "    err = os.environ.get('FAKE_SEND_ERR', '')\n"
        "    if '--outside' in args and err == 'not sent: outside your space':\n"
        "        raise SystemExit(0)\n"
        "    if err:\n"
        "        sys.stderr.write(err)\n"
        "        raise SystemExit(int(os.environ.get('FAKE_SEND_CODE', '3')))\n"
        "    raise SystemExit(0)\n"
        "raise SystemExit(1)\n",
    )
    _write_tool(
        bindir / "herdr",
        "#!/usr/bin/env python3\n"
        "import json, os, sys\n"
        "from pathlib import Path\n"
        "log = Path(os.environ['FAKE_LOG'])\n"
        "args = sys.argv[1:]\n"
        "record = {'argv': args, 'stdin': ''}\n"
        "with (log / 'herdr.jsonl').open('a', encoding='utf-8') as handle:\n"
        "    handle.write(json.dumps(record) + '\\n')\n"
        "if args[:2] == ['agent', 'list']:\n"
        "    sys.stdout.write((log / 'agents.json').read_text(encoding='utf-8'))\n"
        "    raise SystemExit(0)\n"
        "if args[:2] == ['agent', 'get']:\n"
        "    sys.stdout.write((log / 'agent.json').read_text(encoding='utf-8'))\n"
        "    raise SystemExit(0)\n"
        "if args[:2] == ['agent', 'prompt']:\n"
        "    raise SystemExit(0)\n"
        "if args[:2] == ['agent', 'read']:\n"
        "    sys.stdout.write('\\u276f \\n')\n"
        "    raise SystemExit(0)\n"
        "raise SystemExit(1)\n",
    )
    monkeypatch.setenv("FAKE_LOG", str(logdir))
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ.get('PATH', '')}")
    return logdir


def logged(logdir: Path, name: str) -> list[dict[str, object]]:
    path = logdir / f"{name}.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def _has(logdir: Path, tool: str, head: list[str]) -> list[dict[str, object]]:
    return [
        c
        for c in logged(logdir, tool)
        if isinstance(c.get("argv"), list) and c["argv"][:2] == head
    ]


def run_cli(capsys: pytest.CaptureFixture[str], *args: str) -> tuple[int, str, str]:
    code = cli.main(list(args))
    out, err = capsys.readouterr()
    return code, out, err


def parse_json(out: str) -> dict[str, object]:
    payload = json.loads(out)
    assert isinstance(payload, dict)
    return payload


@pytest.mark.parametrize("expected", ["delivered", "expired"])
def test_handoff_deliver_processes_held_worker_message(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    expected: str,
) -> None:
    busy = worker_agent(status="working", ready=False)
    logdir = install_fakes(tmp_path, monkeypatch, who=worker_who(), agents=[busy])
    monkeypatch.setenv("FAKE_SEND_ERR", "not sent: outside your space")
    req = DeliveryRequest(WORKER_NAME, SUBJECT, BODY)
    sent = send(req, SendOptions(timeout_minutes=10, now=10.0))
    assert sent.receipt_state == "held"
    idle = worker_agent(status="idle", ready=True)
    _ = (logdir / "agent.json").write_text(json.dumps({"result": {"agent": idle}}))
    moment = 610.0 if expected == "expired" else 609.0
    assert cli.main(["handoff", "deliver", "--skip-messages"], now=moment) == 0
    assert "message:" not in capsys.readouterr().out
    scope = ["--division", "OVERSEE"] if expected == "expired" else []
    assert cli.main(["handoff", "deliver", *scope], now=moment) == 0
    receipt = rec.load_receipt(sent.receipt_id)
    assert receipt is not None
    assert receipt.state == expected
    assert f"message: {expected}" in capsys.readouterr().out
    assert send(req, SendOptions(receipt_id=sent.receipt_id)).receipt_state == expected
    assert len(_has(logdir, "herdr", ["agent", "prompt"])) == int(
        expected == "delivered"
    )


def assert_json_shape(payload: Mapping[str, object]) -> None:
    assert tuple(payload) == JSON_FIELDS or set(JSON_FIELDS) <= set(payload)
    for field in JSON_FIELDS:
        assert field in payload
    assert isinstance(payload["ok"], bool)
    assert isinstance(payload["retryable"], bool)
    assert isinstance(payload["refused_walkytalky"], bool)
    for field in (
        "target",
        "kind",
        "route",
        "status",
        "detail",
        "address",
        "wake_id",
        "brief_id",
    ):
        assert isinstance(payload[field], str)


def worker_who(address: str = WORKER_ADDRESS) -> dict[str, object]:
    return {
        "agents": [
            {
                "name": WORKER_NAME,
                "address": address,
                "pane_id": WORKER_PANE,
                "space": {"key": "ap:ao", "label": "ap:ao"},
            }
        ]
    }


def worker_agent(
    *, status: str, ready: bool, focused: bool = False
) -> dict[str, object]:
    return {
        "name": WORKER_NAME,
        "pane_id": WORKER_PANE,
        "agent_status": status,
        "interactive_ready": ready,
        "focused": focused,
    }


def hook_bash(tmp_path: Path, command: str, *, host: str = "claude") -> str:
    payload: dict[str, object]
    if host == "agy":
        payload = {
            "session_id": "interactive-session",
            "cwd": str(tmp_path),
            "toolCall": {"name": "run_command", "args": {"CommandLine": command}},
        }
    elif host == "grok":
        payload = {
            "session_id": "interactive-session",
            "cwd": str(tmp_path),
            "tool_name": "run_terminal_command",
            "tool_input": {"command": command},
        }
    else:
        payload = {
            "session_id": "interactive-session",
            "cwd": str(tmp_path),
            "tool_name": "Bash",
            "tool_input": {"command": command},
        }
    return hook.handle(host, "PreToolUse", payload, environ={}, now=2.0)


def test_oversee_auto_refuses_walkytalky_and_queues_inbox_only(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    logdir = install_fakes(
        tmp_path,
        monkeypatch,
        who=worker_who(),
        agents=[{"name": "oversee", "pane_id": "wOV:p1", "agent_status": "idle"}],
    )
    code, out, _err = run_cli(
        capsys,
        "message",
        "oversee",
        "--subject",
        SUBJECT,
        "--body",
        BODY,
        "--json",
    )
    payload = parse_json(out)
    assert_json_shape(payload)
    assert code == 0
    assert payload["ok"] is True
    assert payload["target"] == "oversee"
    assert payload["refused_walkytalky"] is True
    assert payload["route"] == "inbox"
    assert payload["brief_id"] == ""
    assert payload["wake_id"]
    assert briefs.list_briefs("oversee") == []
    queued = handoffs.list_handoffs("oversee", inbox=True)
    assert any(item.id == payload["wake_id"] for item in queued)
    assert all(
        call["argv"][:2] != ["walky", "send"] for call in logged(logdir, "collie")
    )
    assert all(
        call["argv"][:2] != ["agent", "prompt"] for call in logged(logdir, "herdr")
    )


@pytest.mark.parametrize("status", ["idle", "done"])
@pytest.mark.parametrize(
    "target", [WORKER_NAME, WORKER_PANE, WORKER_ADDRESS, f"local/{WORKER_PANE}#token"]
)
def test_walkytalky_resolves_name_pane_and_address(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    target: str,
    status: str,
) -> None:
    outside = target.startswith("local/")
    address = target if outside else WORKER_ADDRESS
    who = worker_who(address)
    if outside:
        who["self"] = "local/wL:p1#self"
        monkeypatch.setenv("HERDR_PANE_ID", "wL:p1")
        monkeypatch.setenv("FAKE_SEND_ERR", "not sent: outside your space")
        monkeypatch.setattr(
            "agent_ops.divisions.lead_owns_pane",
            lambda pane, _herdr: pane == WORKER_PANE,
        )
    worker = worker_agent(status=status, ready=True)
    logdir = install_fakes(tmp_path, monkeypatch, who=who, agents=[worker])
    code, out, _ = run_cli(capsys, *_msg_args(target))
    payload = parse_json(out)
    assert_json_shape(payload)
    assert code == 0
    assert payload["ok"] is True
    assert (payload["route"], payload["status"], payload["address"]) == (
        "walky",
        "sent",
        address,
    )
    expected = ["walky", "send", address, "--subject", SUBJECT]
    sends = _has(logdir, "collie", ["walky", "send"])
    assert [call["argv"] for call in sends] == (
        [expected, [*expected, "--outside"]] if outside else [expected]
    )
    assert all(str(call["stdin"]).rstrip("\n") == BODY for call in sends)


def test_no_collie_working_pane_is_retryable_and_idle_pane_is_prompted(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    real_which = shutil.which
    monkeypatch.setattr(
        "shutil.which",
        lambda name: None if name == "collie" else real_which(name),
    )
    working = worker_agent(status="working", ready=False)
    logdir = install_fakes(
        tmp_path,
        monkeypatch,
        who=worker_who(),
        agents=[working],
        agent=working,
    )
    code, out, _err = run_cli(capsys, *MSG)
    payload = parse_json(out)
    assert_json_shape(payload)
    assert code == 1
    assert payload["ok"] is False
    assert payload["retryable"] is True
    assert payload["status"] == "retryable"
    assert all(
        call["argv"][:2] != ["agent", "prompt"] for call in logged(logdir, "herdr")
    )

    idle = worker_agent(status="idle", ready=True)
    idle_dir = tmp_path / "idle"
    idle_dir.mkdir()
    logdir = install_fakes(
        idle_dir,
        monkeypatch,
        who=worker_who(),
        agents=[idle],
        agent=idle,
    )
    code, out, _err = run_cli(capsys, *MSG)
    payload = parse_json(out)
    assert_json_shape(payload)
    assert code == 0
    assert payload["ok"] is True
    assert payload["route"] == "idle-prompt"
    prompts = [
        call
        for call in logged(logdir, "herdr")
        if isinstance(call.get("argv"), list)
        and call["argv"][:2] == ["agent", "prompt"]
    ]
    assert prompts


def test_kind_wake_writes_stable_inbox_receipt_and_ack_is_not_completion(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    _ = install_fakes(
        tmp_path,
        monkeypatch,
        who=worker_who(),
        agents=[worker_agent(status="working", ready=False)],
    )
    first_code, first_out, _err = run_cli(
        capsys,
        "message",
        WORKER_NAME,
        "--subject",
        SUBJECT,
        "--body",
        BODY,
        "--kind",
        "wake",
        "--json",
    )
    second_code, second_out, _err = run_cli(
        capsys,
        "message",
        WORKER_NAME,
        "--subject",
        SUBJECT,
        "--body",
        "updated body that must not change the wake id",
        "--kind",
        "wake",
        "--json",
    )
    first = parse_json(first_out)
    second = parse_json(second_out)
    assert_json_shape(first)
    assert first_code == second_code == 0
    assert first["route"] == "inbox"
    assert first["status"] == "queued"
    assert first["wake_id"]
    assert first["wake_id"] == second["wake_id"]
    queued = handoffs.list_handoffs(inbox=True)
    match = next(item for item in queued if item.id == first["wake_id"])
    acknowledged = handoffs.acknowledge(match, now=20.0)
    assert acknowledged is not None
    assert acknowledged.delivered == 20.0
    assert acknowledged.done is None
    found = handoffs.find_handoff(str(first["wake_id"]))
    assert found is not None
    assert found.done is None


def test_pretooluse_guard_denies_raw_prompt_and_oversee_walky(
    tmp_path: Path,
) -> None:
    assert deny_reason("herdr agent prompt worker-1 hello") == HERDR_PROMPT_REASON
    assert (
        deny_reason("/usr/bin/herdr agent prompt worker-1 hello") == HERDR_PROMPT_REASON
    )
    assert deny_reason("env herdr agent prompt worker-1 hello") == HERDR_PROMPT_REASON
    assert deny_reason("collie walky send oversee --subject hi") == OVERSEE_WALKY_REASON
    assert (
        deny_reason("collie walky send oversee-desk --subject hi")
        == OVERSEE_WALKY_REASON
    )
    assert (
        deny_reason("echo ok && herdr agent prompt worker-1 hello")
        == HERDR_PROMPT_REASON
    )
    assert deny_reason("echo ok; collie walky send oversee hi") == OVERSEE_WALKY_REASON
    for command, reason in (
        ("echo ok\nherdr agent prompt worker-1 hello", HERDR_PROMPT_REASON),
        ("echo ok & herdr agent prompt worker-1 hello", HERDR_PROMPT_REASON),
        ("(herdr agent prompt worker-1 hello)", HERDR_PROMPT_REASON),
        ("bash -c 'herdr agent prompt worker-1 hello'", HERDR_PROMPT_REASON),
        ("sh -c 'herdr agent prompt worker-1 hello'", HERDR_PROMPT_REASON),
        ("zsh -c 'herdr agent prompt worker-1 hello'", HERDR_PROMPT_REASON),
        ("command herdr agent prompt worker-1 hello", HERDR_PROMPT_REASON),
        ("env -i herdr agent prompt worker-1 hello", HERDR_PROMPT_REASON),
        ("herdr --json agent prompt worker-1 hello", HERDR_PROMPT_REASON),
        ("echo ok\ncollie walky send oversee --subject hi", OVERSEE_WALKY_REASON),
        ("echo ok & collie walky send oversee --subject hi", OVERSEE_WALKY_REASON),
        ("(collie walky send oversee --subject hi)", OVERSEE_WALKY_REASON),
        ("bash -c 'collie walky send oversee --subject hi'", OVERSEE_WALKY_REASON),
        ("command collie walky send oversee --subject hi", OVERSEE_WALKY_REASON),
        ("env -i collie walky send oversee --subject hi", OVERSEE_WALKY_REASON),
    ):
        assert deny_reason(command) == reason
    assert deny_reason("collie walky send worker-1 --subject hi") == ""
    assert (
        deny_reason("agent-ops message worker-1 --subject 'four word subject here'")
        == ""
    )
    assert deny_reason("agent-ops dispatch repo 'do the work'") == ""

    for host in ("claude", "codex", "grok", "agy"):
        denied_prompt = hook_bash(
            tmp_path, "herdr agent prompt worker-1 hello", host=host
        )
        denied_oversee = hook_bash(
            tmp_path, "collie walky send oversee --subject hi", host=host
        )
        allowed_worker = hook_bash(
            tmp_path, "collie walky send worker-1 --subject hi", host=host
        )
        allowed_message = hook_bash(
            tmp_path,
            "agent-ops message worker-1 --subject 'four word subject here' --body hi",
            host=host,
        )
        assert HERDR_PROMPT_REASON in denied_prompt
        assert "deny" in denied_prompt
        assert OVERSEE_WALKY_REASON in denied_oversee
        assert allowed_worker == ""
        assert allowed_message == ""


def test_guard_denies_live_oversee_pane_and_address(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    address = "space/wGQ:p35#sfx"
    who = {
        "agents": [{"name": "oversee", "address": address, "space": {"key": "oversee"}}]
    }
    _ = install_fakes(
        tmp_path,
        monkeypatch,
        who=who,
        agents=[{"name": "oversee", "pane_id": "wGQ:p35"}],
    )
    assert deny_reason("collie walky send wGQ:p35") == OVERSEE_WALKY_REASON
    assert deny_reason(f"collie walky send {address}") == OVERSEE_WALKY_REASON
    assert deny_reason("collie walky send space/wGQ:p35") == OVERSEE_WALKY_REASON
    monkeypatch.setattr("agent_ops.message_guard._pane", lambda _address: "")
    assert deny_reason("collie walky send space/wGQ:p35") == OVERSEE_WALKY_REASON
    assert OVERSEE_WALKY_REASON in hook_bash(tmp_path, "collie walky send wGQ:p35")
    assert OVERSEE_WALKY_REASON in hook_bash(tmp_path, f"collie walky send {address}")


def test_subject_and_body_usage_errors_and_json_shape(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    logdir = install_fakes(
        tmp_path,
        monkeypatch,
        who=worker_who(),
        agents=[worker_agent(status="idle", ready=True)],
    )
    short = run_cli(
        capsys,
        "message",
        WORKER_NAME,
        "--subject",
        "too short",
        "--body",
        BODY,
        "--json",
    )
    long = run_cli(
        capsys,
        "message",
        WORKER_NAME,
        "--subject",
        "one two three four five six seven",
        "--body",
        BODY,
        "--json",
    )
    wide_subject = "aaaa bbbb cccc " + "d" * 48
    wide_args = ("message", WORKER_NAME, "--subject", wide_subject, "--body", BODY)
    wide = run_cli(capsys, *wide_args, "--json")
    assert len(wide_subject) == 63
    assert len(wide_subject.split()) == 4
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))
    missing_body = run_cli(
        capsys,
        "message",
        WORKER_NAME,
        "--subject",
        SUBJECT,
        "--json",
    )
    assert short[0] == long[0] == wide[0] == missing_body[0] == 2
    assert all(
        call["argv"][:2] != ["walky", "send"] for call in logged(logdir, "collie")
    )

    monkeypatch.setattr(sys, "stdin", io.StringIO(BODY))
    code, out, _err = run_cli(
        capsys,
        "message",
        WORKER_NAME,
        "--subject",
        SUBJECT,
        "--json",
    )
    payload = parse_json(out)
    assert_json_shape(payload)
    assert code == 0
    assert payload["ok"] is True


def test_live_collie_targets_match_pane_from_address(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    live_address = "ap:ao/w1:p2#live"
    who = {
        "targets": [
            {
                "name": "collie-worker",
                "address": live_address,
                "label": "worker-1",
                "space": {"key": "ap:ao", "label": "ap:ao"},
            }
        ]
    }
    logdir = install_fakes(
        tmp_path,
        monkeypatch,
        who=who,
        agents=[worker_agent(status="idle", ready=True)],
    )
    code, out, _err = run_cli(
        capsys,
        "message",
        WORKER_PANE,
        "--subject",
        SUBJECT,
        "--body",
        BODY,
        "--json",
    )
    payload = parse_json(out)
    assert_json_shape(payload)
    assert code == 0
    assert payload["ok"] is True
    assert payload["route"] == "walky"
    assert payload["address"] == live_address
    sends = _has(logdir, "collie", ["walky", "send"])
    assert len(sends) == 1
    argv = sends[0]["argv"]
    assert isinstance(argv, list)
    assert argv[:3] == ["walky", "send", live_address]


def test_herdr_name_resolves_to_collie_pane_when_who_name_differs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    live_address = "ap:ao/w1:p2#live"
    who = {
        "targets": [
            {
                "name": "walky-worker",
                "address": live_address,
                "space": {"key": "ap:ao", "label": "ap:ao"},
            }
        ]
    }
    logdir = install_fakes(
        tmp_path,
        monkeypatch,
        who=who,
        agents=[worker_agent(status="idle", ready=True)],
    )
    code, out, _err = run_cli(capsys, *MSG)
    payload = parse_json(out)
    assert_json_shape(payload)
    assert code == 0
    assert payload["ok"] is True
    assert payload["route"] == "walky"
    assert payload["address"] == live_address
    sends = _has(logdir, "collie", ["walky", "send"])
    assert len(sends) == 1
    argv = sends[0]["argv"]
    assert isinstance(argv, list)
    assert argv[2] == live_address


def _msg_args(target: str, *extra: str) -> tuple[str, ...]:
    return ("message", target, "--subject", SUBJECT, "--body", BODY, *extra, "--json")


def test_oversee_wake_queues_inbox_without_brief_or_prompt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    ovr = [{"name": "oversee", "pane_id": "wOV:p1", "agent_status": "working"}]
    logdir = install_fakes(tmp_path, monkeypatch, who=worker_who(), agents=ovr)
    code, out, _ = run_cli(capsys, *_msg_args("oversee", "--kind", "wake"))
    p = parse_json(out)
    assert_json_shape(p)
    assert (
        code,
        p["ok"],
        p["route"],
        p["status"],
        p["refused_walkytalky"],
        p["brief_id"],
    ) == (0, True, "inbox", "queued", True, "")
    assert (bool(p["wake_id"]), briefs.list_briefs("oversee")) == (True, [])
    assert any(
        i.id == p["wake_id"] for i in handoffs.list_handoffs("oversee", inbox=True)
    )
    assert all(c["argv"][:2] != ["walky", "send"] for c in logged(logdir, "collie"))
    assert all(c["argv"][:2] != ["agent", "prompt"] for c in logged(logdir, "herdr"))


def test_collie_send_refusals_fallback_or_fail(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv(
        "FAKE_SEND_ERR", "walky talky: run this inside a pane, or send from the phone"
    )
    idle = worker_agent(status="idle", ready=True)
    logdir = install_fakes(
        tmp_path, monkeypatch, who=worker_who(), agents=[idle], agent=idle
    )
    code, out, _ = run_cli(capsys, *MSG)
    assert (code, parse_json(out)["route"]) == (0, "idle-prompt")
    assert _has(logdir, "herdr", ["agent", "prompt"])

    working, busy = worker_agent(status="working", ready=False), tmp_path / "busy"
    busy.mkdir()
    logdir = install_fakes(
        busy, monkeypatch, who=worker_who(), agents=[working], agent=working
    )
    code, out, _ = run_cli(capsys, *MSG)
    assert (code, parse_json(out)["retryable"]) == (1, True)
    assert not _has(logdir, "herdr", ["agent", "prompt"])

    monkeypatch.setenv("FAKE_SEND_ERR", "not sent: outside your space")
    other = tmp_path / "out"
    other.mkdir()
    who = worker_who(f"peer/{WORKER_PANE}#token")
    who["self"] = "local/wL:p1#self"
    monkeypatch.setenv("HERDR_PANE_ID", "wL:p1")
    monkeypatch.setattr(
        "agent_ops.divisions.lead_owns_pane",
        lambda *_: pytest.fail("remote pane reached local ownership check"),
    )
    logdir = install_fakes(other, monkeypatch, who=who, agents=[idle], agent=idle)
    code, out, _ = run_cli(capsys, *MSG)
    p = parse_json(out)
    assert (code, p["ok"], "outside your space" in str(p["detail"])) == (1, False, True)
    sends = _has(logdir, "collie", ["walky", "send"])
    assert sends
    assert all(
        isinstance(c["argv"], list) and "--outside" not in c["argv"] for c in sends
    )
    assert not _has(logdir, "herdr", ["agent", "prompt"])


@pytest.mark.parametrize(
    ("command", "reason"),
    [
        ("if true; then herdr agent prompt worker-1 hello; fi", HERDR_PROMPT_REASON),
        ("while true; do herdr agent prompt worker-1 hello; done", HERDR_PROMPT_REASON),
        ("{ herdr agent prompt worker-1 hello; }", HERDR_PROMPT_REASON),
        ("! herdr agent prompt worker-1 hello", HERDR_PROMPT_REASON),
        (
            "if true; then collie walky send oversee --subject hi; fi",
            OVERSEE_WALKY_REASON,
        ),
        ("herdr --session named agent prompt worker-1 hello", HERDR_PROMPT_REASON),
        ("herdr --machine box agent prompt worker-1 hello", HERDR_PROMPT_REASON),
        ("herdr --remote host agent prompt worker-1 hello", HERDR_PROMPT_REASON),
        (
            "herdr --remote-keybindings local agent prompt worker-1 hello",
            HERDR_PROMPT_REASON,
        ),
        ("herdr --session=named agent prompt worker-1 hello", HERDR_PROMPT_REASON),
        ("command -p herdr agent prompt worker-1 hello", HERDR_PROMPT_REASON),
        ("env -u HOME herdr agent prompt worker-1 hello", HERDR_PROMPT_REASON),
        ("env -u HOME collie walky send oversee --subject hi", OVERSEE_WALKY_REASON),
        ("env -iu HOME herdr agent prompt worker-1 hello", HERDR_PROMPT_REASON),
        ("env -iu HOME collie walky send oversee --subject hi", OVERSEE_WALKY_REASON),
        ("env -iC /tmp herdr agent prompt worker-1 hello", HERDR_PROMPT_REASON),
        ('"herdr" agent prompt worker-1 hello', HERDR_PROMPT_REASON),
        ("'collie' walky send oversee --subject hi", OVERSEE_WALKY_REASON),
    ],
)
def test_guard_denies_practical_wrappers(command: str, reason: str) -> None:
    assert deny_reason(command) == reason


def test_match_rows_and_wake_accept_tokenless_walky_address(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    tokened = "member/w1:p2#tok"
    row: dict[str, object] = {
        "name": WORKER_NAME,
        "address": tokened,
        "pane_id": WORKER_PANE,
    }
    assert match_rows([row], "member/w1:p2")
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    idle = [worker_agent(status="idle", ready=True)]
    logdir = install_fakes(tmp_path, monkeypatch, who={"agents": [row]}, agents=idle)
    code, out, _ = run_cli(capsys, *_msg_args("member/w1:p2"))
    p = parse_json(out)
    assert (code, p["route"], p["address"]) == (0, "walky", tokened)
    code, out, _ = run_cli(capsys, *_msg_args("member/w1:p2", "--kind", "wake"))
    p = parse_json(out)
    assert (code, p["route"]) == (0, "inbox")
    match = next(i for i in handoffs.list_handoffs(inbox=True) if i.id == p["wake_id"])
    assert match.division == f"agent:{WORKER_NAME}"
    assert all(
        c["argv"][:2] != ["walky", "send"] or c["argv"][2] == tokened
        for c in logged(logdir, "collie")
        if isinstance(c.get("argv"), list)
    )


def test_kind_wake_refuses_unresolved_slash_address(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    _ = install_fakes(
        tmp_path,
        monkeypatch,
        who=worker_who(),
        agents=[worker_agent(status="idle", ready=True)],
    )
    code, out, _ = run_cli(capsys, *_msg_args("no/such/pane", "--kind", "wake"))
    p = parse_json(out)
    assert_json_shape(p)
    assert (code, p["ok"], p["detail"]) == (
        1,
        False,
        "unsafe message recipient 'no/such/pane'",
    )


def test_tokenless_oversee_address_routes_without_walkytalky(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    who = {
        "agents": [
            {
                "name": "oversee",
                "address": "space/wGQ:p35#sfx",
                "space": {"key": "oversee"},
            }
        ]
    }
    logdir = install_fakes(
        tmp_path,
        monkeypatch,
        who=who,
        agents=[{"name": "oversee", "pane_id": "wGQ:p35"}],
    )
    code, out, _ = run_cli(capsys, *_msg_args("space/wGQ:p35", "--kind", "wake"))
    p = parse_json(out)
    assert (code, p["refused_walkytalky"], p["route"]) == (0, True, "inbox")
    assert all(c["argv"][:2] != ["walky", "send"] for c in logged(logdir, "collie"))


def test_kind_wake_resolves_live_walky_address(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    _ = install_fakes(
        tmp_path,
        monkeypatch,
        who=worker_who(),
        agents=[worker_agent(status="working", ready=False)],
    )
    code, out, _ = run_cli(capsys, *_msg_args(WORKER_ADDRESS, "--kind", "wake"))
    p = parse_json(out)
    assert_json_shape(p)
    assert (code, p["route"]) == (0, "inbox")
    match = next(i for i in handoffs.list_handoffs(inbox=True) if i.id == p["wake_id"])
    assert match.division == f"agent:{WORKER_NAME}"


def test_guard_bounds_inventory_lookup_and_fails_closed_on_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from agent_ops.commands import COMMAND_TIMEOUT, TIMED_OUT, CommandResult

    seen: list[float] = []

    def timed_out(_args: object) -> CommandResult:
        seen.append(COMMAND_TIMEOUT.get())
        return CommandResult(TIMED_OUT, "", "timeout")

    monkeypatch.setattr("agent_ops.message_walky.collie_runner", lambda: timed_out)
    monkeypatch.setattr("agent_ops.commands.make_runner", lambda *_a, **_k: timed_out)
    assert deny_reason("collie walky send wGQ:p35 --subject hi") == OVERSEE_WALKY_REASON
    assert (bool(seen), all(v <= 2.0 for v in seen)) == (True, True)


def test_guard_fails_closed_for_pane_sends_without_inventory() -> None:
    for tgt in ("wGQ:p35", "space/wGQ:p35", "space/wGQ:p35#sfx", "oversee"):
        assert (
            deny_reason(f"collie walky send {tgt} --subject hi") == OVERSEE_WALKY_REASON
        )
    assert deny_reason("collie walky send worker-1 --subject hi") == ""


def test_guard_allows_worker_pane_when_inventory_loads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ = install_fakes(
        tmp_path,
        monkeypatch,
        who=worker_who(),
        agents=[worker_agent(status="idle", ready=True)],
    )
    assert deny_reason(f"collie walky send {WORKER_PANE} --subject hi") == ""
    assert deny_reason("collie walky send wGQ:p35 --subject hi") == ""
    assert deny_reason("collie walky send oversee --subject hi") == OVERSEE_WALKY_REASON


def test_wake_refuses_unresolved_pane_when_inventory_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    logdir = install_fakes(tmp_path, monkeypatch, who={"agents": []}, agents=[])
    for name in ("collie", "herdr"):
        _write_tool(logdir.parent / "fake-bin" / name, "#!/bin/sh\nexit 1\n")
    code, out, _ = run_cli(capsys, *_msg_args("wOV:p1", "--kind", "wake"))
    p = parse_json(out)
    assert_json_shape(p)
    assert (code, p["ok"], p["wake_id"]) == (1, False, "")
    inbox = tmp_path / "state" / "agent-ops" / "handoffs" / "inbox"
    assert not (inbox / "agent:wOV:p1.json").exists()
    assert not (inbox / "oversee.json").exists()


def test_check_stale_separates_leftover_findings_from_scan_errors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    folder = tmp_path / "state" / "agent-ops" / "messages"
    folder.mkdir(parents=True)
    unread = folder / "m-bad.json"
    _ = unread.write_text("{", encoding="utf-8")
    unread.chmod(0)
    code, _out, err = run_cli(capsys, "message", "check-stale")
    assert code == 1
    assert "unreadable receipt m-bad.json" in err
    jcode, jout, _jerr = run_cli(capsys, "message", "check-stale", "--json")
    payload = parse_json(jout)
    assert (jcode, payload["findings"]) == (1, [])
    assert payload["errors"] == ["message: unreadable receipt m-bad.json"]
    held = rec.open_receipt(
        rec.NewReceipt("worker-1", SUBJECT, BODY, "auto", "idle-only", 1),
        now=10.0,
    )
    _ = rec.update_receipt(held, rec.ReceiptUpdate(state="held"))
    _code, _out, both = run_cli(capsys, "message", "check-stale")
    assert "message: stale" in both
    assert "unreadable receipt m-bad.json" in both
    unread.chmod(0o644)


def test_escalate_skips_receipt_delivered_after_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dataclasses import replace

    from agent_ops.message_stale import _escalate, check_stale

    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    held = rec.open_receipt(
        rec.NewReceipt("worker-1", SUBJECT, BODY, "auto", "idle-only", 1), now=10.0
    )
    _ = rec.update_receipt(held, rec.ReceiptUpdate(state="held"))

    def race_retry(
        receipt: rec.MessageReceipt, *, now: float, root: Path | None
    ) -> tuple[rec.MessageReceipt, bool]:
        live = rec.load_receipt(receipt.id, root=root) or receipt
        _ = rec.update_receipt(live, rec.ReceiptUpdate(state="delivered"), root=root)
        return live, True

    monkeypatch.setattr("agent_ops.message_stale._retry", race_retry)
    scan = check_stale(now=80.0)
    after = rec.load_receipt(held.id)
    assert after is not None
    assert (after.state, after.escalation_state, scan.escalated, scan.findings) == (
        "delivered",
        "none",
        0,
        (),
    )
    kept, stepped = _escalate(
        replace(after, state="held", escalation_state="none"),
        now=80.0,
        root=None,
        retried=True,
    )
    assert (
        kept.state,
        kept.escalation_state,
        stepped,
        briefs.list_briefs("oversee"),
    ) == ("delivered", "none", False, [])
    stale = rec.update_receipt(after, rec.ReceiptUpdate(state="held"))
    _ = rec.update_receipt(stale, rec.ReceiptUpdate(escalation_state="leader"))
    _ = rec.update_receipt(stale, rec.ReceiptUpdate(state="held", detail="late send"))
    kept_state = rec.load_receipt(stale.id)
    assert kept_state is not None
    assert (kept_state.escalation_state, kept_state.detail) == ("leader", "late send")


def test_escalate_reloads_before_leader_brief_and_oversee_wake(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agent_ops.message_stale import _escalate

    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    held = rec.open_receipt(
        rec.NewReceipt("worker-1", SUBJECT, BODY, "auto", "idle-only", 1), now=10.0
    )
    retried = rec.update_receipt(
        held, rec.ReceiptUpdate(state="held", escalation_state="retried")
    )

    def deliver_now(_target: str) -> str:
        live = rec.load_receipt(retried.id) or retried
        _ = rec.update_receipt(live, rec.ReceiptUpdate(state="delivered"))
        return "oversee"

    monkeypatch.setattr("agent_ops.message_stale.owner_division", deliver_now)
    kept, stepped = _escalate(retried, now=80.0, root=None, retried=True)
    assert (
        kept.state,
        kept.escalation_state,
        stepped,
        briefs.list_briefs("oversee"),
    ) == ("delivered", "retried", False, [])
    blocked = rec.open_receipt(
        rec.NewReceipt("worker-2", SUBJECT, BODY, "auto", "idle-only", 1), now=11.0
    )
    blocked = rec.update_receipt(
        blocked, rec.ReceiptUpdate(state="held", escalation_state="leader")
    )
    with rec.send_lock(blocked.id):
        worker = threading.Thread(
            target=lambda: _escalate(blocked, now=80.0, root=None, retried=True)
        )
        worker.start()
        worker.join(0.2)
        assert worker.is_alive()
        _ = rec.update_receipt(
            rec.load_receipt(blocked.id) or blocked,
            rec.ReceiptUpdate(state="delivered"),
        )
    worker.join(1)
    kept_blocked = rec.load_receipt(blocked.id)
    assert kept_blocked is not None
    assert (
        kept_blocked.state,
        kept_blocked.escalation_state,
        briefs.list_briefs("oversee"),
    ) == ("delivered", "leader", [])


def test_message_resolves_offloaded_agent_on_herdr_machine(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agent_ops.commands import CommandResult

    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    cfg = tmp_path / "config" / "agent-practice"
    cfg.mkdir(parents=True)
    _ = (cfg / "host.toml").write_text(
        '[[offload]]\nname = "desk-a"\nenabled = true\nherdr_machine = "desk-a-herdr"\n\n'
        '[[offload]]\nname = "desk-b"\nenabled = true\nherdr_machine = "desk-b-herdr"\n',
        encoding="utf-8",
    )
    dispatches = tmp_path / "state" / "agent-ops" / "dispatches"
    dispatches.mkdir(parents=True)
    _ = (dispatches / "d-rem.json").write_text(
        json.dumps(
            {
                "agent": "ao-remote-1",
                "pane": "w3:p2",
                "machine": "desk-a",
                "division": "sys",
            }
        ),
        encoding="utf-8",
    )
    st_a = {
        "name": "ao-remote-1",
        "pane_id": "w3:p2",
        "agent_status": "idle",
        "interactive_ready": True,
        "focused": False,
    }
    st_b = {
        "name": "ao-remote-2",
        "pane_id": "w4:p2",
        "agent_status": "idle",
        "interactive_ready": True,
        "focused": False,
    }
    dup_a = {
        "name": "ao-dup-a",
        "pane_id": "w9:p9",
        "agent_status": "idle",
        "interactive_ready": True,
        "focused": False,
    }
    dup_b = {
        "name": "ao-dup-b",
        "pane_id": "w9:p9",
        "agent_status": "idle",
        "interactive_ready": True,
        "focused": False,
    }
    by_mach = {"": [], "desk-a-herdr": [st_a, dup_a], "desk-b-herdr": [st_b, dup_b]}
    calls: list[list[str]] = []

    def fake_herdr(argv: object) -> CommandResult:
        cmd = list(argv) if isinstance(argv, (list, tuple)) else []
        calls.append(cmd)
        mach, sub = (
            (cmd[1], cmd[2:]) if len(cmd) >= 2 and cmd[0] == "--machine" else ("", cmd)
        )
        rows = by_mach.get(mach, [])
        if sub[:2] == ["agent", "list"]:
            return CommandResult(0, json.dumps({"result": {"agents": rows}}), "")
        if sub[:2] == ["agent", "get"]:
            hit = next((r for r in rows if r["name"] == sub[2]), {})
            return CommandResult(0, json.dumps({"result": {"agent": hit}}), "")
        if sub[:2] == ["agent", "read"]:
            return CommandResult(0, "\u276f \n", "")
        return CommandResult(0, "{}", "")

    real_which = shutil.which
    monkeypatch.setattr(
        "shutil.which",
        lambda name: "/usr/bin/collie" if name == "collie" else real_which(name),
    )
    assert (
        send(
            DeliveryRequest("ao-remote-1", SUBJECT, BODY, herdr=fake_herdr)
        ).receipt_state
        == "delivered"
    )
    assert any(c[:4] == ["--machine", "desk-a-herdr", "agent", "prompt"] for c in calls)
    assert (
        send(
            DeliveryRequest("ao-remote-2", SUBJECT, BODY, herdr=fake_herdr)
        ).receipt_state
        == "delivered"
    )
    assert any(c[:4] == ["--machine", "desk-b-herdr", "agent", "prompt"] for c in calls)
    assert (
        send(
            DeliveryRequest("desk-a/w3:p2", SUBJECT, BODY, herdr=fake_herdr)
        ).receipt_state
        == "delivered"
    )
    assert (
        send(
            DeliveryRequest("desk-b-herdr/w9:p9", SUBJECT, BODY, herdr=fake_herdr)
        ).receipt_state
        == "delivered"
    )
    assert (
        send(DeliveryRequest("w9:p9", SUBJECT, BODY, herdr=fake_herdr)).receipt_state
        == "held"
    )
    st_a["agent_status"], st_a["interactive_ready"] = "working", False
    held = send(DeliveryRequest("ao-remote-1", SUBJECT, BODY, herdr=fake_herdr))
    assert (
        held.receipt_state,
        "held until the pane is idle" in held.result.detail,
    ) == ("held", True)
    forced = send(
        DeliveryRequest("ao-remote-1", SUBJECT, BODY, herdr=fake_herdr),
        SendOptions(delivery="force"),
    )
    assert forced.receipt_state == "delivered"


def test_message_priority_flags_tagging_oversee_and_receipt_ordering(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    logdir = install_fakes(
        tmp_path,
        monkeypatch,
        who=worker_who(),
        agents=[worker_agent(status="idle", ready=True)],
    )
    code, out, _ = run_cli(
        capsys,
        "message",
        WORKER_NAME,
        "--subject",
        SUBJECT,
        "--body",
        BODY,
        "--urgent",
        "--json",
    )
    payload = parse_json(out)
    assert (code, payload["priority"]) == (0, "urgent")
    sent_argv = _has(logdir, "collie", ["walky", "send"])[0]["argv"]
    assert isinstance(sent_argv, list)
    assert f"[URGENT] {SUBJECT}" in sent_argv

    with pytest.raises(SystemExit) as exc:
        _ = cli.main(
            [
                "message",
                WORKER_NAME,
                "--subject",
                SUBJECT,
                "--body",
                BODY,
                "--urgent",
                "--priority",
                "low",
            ]
        )
    assert exc.value.code == 2

    code, out, _ = run_cli(
        capsys,
        "message",
        "oversee",
        "--subject",
        SUBJECT,
        "--body",
        BODY,
        "--urgent",
        "--json",
    )
    ovr_payload = parse_json(out)
    assert (code, ovr_payload["priority"]) == (0, "urgent")
    assert ovr_payload["route"] == "inbox"
    assert ovr_payload["brief_id"] == ""
    assert briefs.list_briefs("oversee") == []
    ovr_inbox = handoffs.find_handoff(str(ovr_payload["wake_id"]))
    assert ovr_inbox is not None
    assert ovr_inbox.priority == "urgent"
    assert f"[URGENT] {SUBJECT}" in ovr_inbox.message

    busy = worker_agent(status="working", ready=False)
    _ = (logdir / "agent.json").write_text(json.dumps({"result": {"agent": busy}}))
    low = send(
        DeliveryRequest(WORKER_NAME, SUBJECT, BODY, priority="low"),
        SendOptions(now=10.0),
    )
    urg = send(
        DeliveryRequest(WORKER_NAME, SUBJECT, BODY, priority="urgent"),
        SendOptions(now=20.0),
    )
    assert [
        r.id for r in rec.list_receipts() if r.id in {low.receipt_id, urg.receipt_id}
    ] == [
        urg.receipt_id,
        low.receipt_id,
    ]
    raw_path = rec.receipts_dir() / f"{low.receipt_id}.json"
    raw_obj = json.loads(raw_path.read_text(encoding="utf-8"))
    del raw_obj["priority"]
    _ = raw_path.write_text(json.dumps(raw_obj), encoding="utf-8")
    loaded = rec.load_receipt(low.receipt_id)
    assert loaded is not None
    assert loaded.priority == "normal"

    wake_code, wake_out, _ = run_cli(
        capsys,
        "message",
        WORKER_NAME,
        "--kind",
        "wake",
        "--subject",
        SUBJECT,
        "--body",
        BODY,
        "--urgent",
        "--json",
    )
    wake_payload = parse_json(wake_out)
    assert (wake_code, wake_payload["priority"]) == (0, "urgent")
    wake_notice = handoffs.find_handoff(str(wake_payload["wake_id"]))
    assert wake_notice is not None
    assert wake_notice.priority == "urgent"

    forced = send(
        DeliveryRequest(WORKER_NAME, SUBJECT, BODY, priority="high"),
        SendOptions(delivery="force"),
    )
    assert (forced.receipt_state, forced.priority) == ("delivered", "high")
    prompt_calls = _has(logdir, "herdr", ["agent", "prompt"])
    assert any(f"[HIGH] {SUBJECT}" in str(call["argv"]) for call in prompt_calls)

    from agent_ops import desk_hook, message_composer, message_idle, message_stale
    from agent_ops.commands import make_runner
    from agent_ops.jsontypes import JsonObject

    urg_rec = rec.load_receipt(urg.receipt_id)
    assert urg_rec is not None
    assert "[URGENT]" in message_stale.finding(urg_rec)

    wakes: list[tuple[str, str]] = []
    monkeypatch.setattr(
        desk_hook,
        "wake",
        lambda div, reason: wakes.append((div, reason)) or False,
    )
    gone_req = DeliveryRequest("w-gone", SUBJECT, BODY, priority="urgent")
    gone = message_composer.target_gone(
        gone_req, JsonObject(division="ops"), "d-gone", None
    )
    gone_brief = briefs.list_briefs("ops")[0]
    assert (gone.status, gone_brief.severity) == ("target-gone", "blocker")
    assert f"[URGENT] {SUBJECT}" in gone_brief.summary
    assert len(wakes) == 1

    idle = worker_agent(status="idle", ready=True)
    _ = (logdir / "agents.json").write_text(json.dumps({"result": {"agents": [idle]}}))
    _ = (logdir / "agent.json").write_text(json.dumps({"result": {"agent": idle}}))
    idle_res = message_idle.deliver_idle(
        DeliveryRequest(WORKER_NAME, SUBJECT, BODY, priority="urgent"),
        make_runner("herdr"),
    )
    assert idle_res.ok is True
    assert any(
        f"[URGENT] {SUBJECT}" in str(call["argv"])
        for call in _has(logdir, "herdr", ["agent", "prompt"])
    )

    _ = (logdir / "agents.json").write_text(json.dumps({"result": {"agents": [busy]}}))
    _ = (logdir / "agent.json").write_text(json.dumps({"result": {"agent": busy}}))
    esc_rec = rec.update_receipt(urg_rec, rec.ReceiptUpdate(escalation_state="leader"))
    _ = message_stale.check_stale(now=10_000.0)
    ovr_notices = handoffs.list_handoffs("oversee", inbox=True)
    assert any(
        esc_rec.id in notice.message and notice.priority == "urgent"
        for notice in ovr_notices
    )


def test_oversee_info_is_a_passive_brief(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("AGENT_OPS_CHAT_SUBJECT", "fixture")

    def unexpected_wake(_moment: float) -> None:
        pytest.fail("info must not flush the Oversee inbox")

    monkeypatch.setattr(desk_handoffs, "_flush_oversee_message", unexpected_wake)
    title, summary = (
        "Animation tooling research complete",
        "The findings are in the ledger.",
    )
    args = _msg_args("oversee", "--kind", "info", "--subject", title, "--body", summary)
    first = run_cli(capsys, *args)
    assert first == run_cli(capsys, *args)
    assert first[0] == 0
    code, out, _ = run_cli(capsys, *args, "--urgent")
    assert code == 2
    assert parse_json(out)["status"] == "usage"
    receipt = parse_json(first[1])
    [brief] = briefs.list_briefs("oversee")
    assert (receipt["route"], receipt["brief_id"]) == ("brief", brief.id)
    assert (brief.title, brief.summary, brief.severity) == (title, summary, "info")
    assert not handoffs.list_handoffs("oversee", include_done=True)

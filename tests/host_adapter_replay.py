"""Replay packaged hook processes offline. No host UI, model or wake API is exercised."""

from __future__ import annotations

import json
import shlex
import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

PLUGIN = Path(__file__).resolve().parents[1] / "plugin"
MANIFEST = {
    "claude": "hooks.json",
    "codex": "codex/hooks.json",
    "grok": "grok/agent-ops-gate.json",
}
SID = "scratch-receiver"


def hook(root: Path, host: str, event: str, payload: dict[str, object]) -> str:
    hooks = root / "plugin/hooks"
    if host in MANIFEST:
        rows = json.loads((hooks / MANIFEST[host]).read_text())["hooks"][event]
        command = rows[0]["hooks"][0]["command"]
        tokens = shlex.split(
            command.replace("__PLUGIN_ROOT__", "${CLAUDE_PLUGIN_ROOT}")
        )
        assert tokens == [
            f"AGENT_RUNS_HOOK_HOST={host}",
            "python3",
            *(["-B"] if host == "codex" else []),
            "${CLAUDE_PLUGIN_ROOT}/hooks/common/hook.py",
            event,
            "||",
            "true",
        ]
    # Run the common entry directly to expose failures hidden by the shell fallback.
    return subprocess.check_output(
        [sys.executable, "-B", str(hooks / "common/hook.py"), event],
        cwd=root,
        env={
            "HOME": str(root),
            "PATH": str(root),
            "AGENT_RUNS_HOOK_HOST": host,
            "AGENT_OPS_DISPATCH_ID": "scratch" if event == "PreToolUse" else "",
            "AGENT_RUNS_NO_TICK": "1",
        },
        input=json.dumps({**payload, "session_id": SID, "cwd": str(root)}),
        text=True,
        timeout=10,
    )


def questions(root: Path) -> None:
    fixtures = PLUGIN / "tests/fixtures"
    for host, name in (
        ("codex", "codex-0.177.3-pre-request-user-input.json"),
        ("grok", "grok-1.0.100-pre-ask-user-question.json"),
    ):
        assert not hook(
            root, host, "PreToolUse", json.loads((fixtures / name).read_text())
        )
    for tool in (
        "functions.request_user_input_async",
        "message_user__request_user_input",
    ):
        assert not hook(root, "codex", "PreToolUse", {"tool_name": tool})
    # test_hook_files.py runs the packaged agy command from plugin/hooks.json.
    payload = json.loads((fixtures / "agy-1.6.2-pre-ask-question.json").read_text())
    assert not hook(root, "agy", "PreToolUse", payload)
    reply = hook(root, "claude", "PreToolUse", {"tool_name": "AskUserQuestion"})
    assert json.loads(reply)["hookSpecificOutput"]["permissionDecision"] == "deny"
    events = root / ".local/state/agent-ops/events.jsonl"
    rows = [json.loads(line) for line in events.read_text().splitlines()]
    assert not any(row["kind"] == "hook-error" for row in rows)
    seen = [(r["host"], r["kind"]) for r in rows if r.get("guard") == "owner_question"]
    assert seen == [
        *(
            (host, "guard-would-deny")
            for host in ("codex", "grok", "codex", "codex", "agy")
        ),
        ("claude", "guard-deny"),
    ]


def inbox(root: Path) -> None:
    notice = subprocess.check_output(
        [
            sys.executable,
            "-B",
            "-c",
            """
from agent_ops import inbox_delivery, wake
inbox_delivery.bind_session("scratch", "claude", "scratch-receiver", enrolled=True)
opts = wake.WakeOptions(pointer=True, sender="fixture")
print(wake.wake_agent("fixture", "private-body", division="scratch", opts=opts).detail)
""",
        ],
        cwd=root,
        env={
            "HOME": str(root),
            "PATH": str(root),
            "PYTHONPATH": str(root / "plugin/scripts"),
        },
        text=True,
        timeout=10,
    ).strip()
    assert notice
    for host in ("grok", "codex", "agy"):
        assert not hook(root, host, "Stop", {})
    assert not hook(root, "claude", "Stop", {"stop_hook_active": True})
    assert not hook(root, "claude", "UserPromptSubmit", {"agent_id": "child"})
    prompt = hook(root, "claude", "UserPromptSubmit", {"prompt": "draft"})
    context = json.loads(prompt)["hookSpecificOutput"]["additionalContext"]
    assert notice in context
    assert "private-body" not in context
    assert not hook(root, "claude", "Stop", {})
    path = root / ".local/state/agent-ops/handoffs/inbox/scratch.delivery.json"
    record = json.loads(path.read_text())["messages"][notice]
    assert record["attempts"] == 1
    assert record["state"] == "offered"


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Replay requires Python assertions.")
    with TemporaryDirectory() as folder:
        scratch = Path(folder)
        for name in ("scripts", "hooks"):
            shutil.copytree(
                PLUGIN / name,
                scratch / "plugin" / name,
                ignore=shutil.ignore_patterns("__pycache__"),
            )
        questions(scratch)
        inbox(scratch)
        events = scratch / ".local/state/agent-ops/events.jsonl"
        assert all(
            json.loads(line)["kind"] != "hook-error"
            for line in events.read_text().splitlines()
        )
        print(
            "Offline hook process replay passed. Native client delivery remains unverified."
        )

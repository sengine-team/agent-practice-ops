"""Replay Oversee wake delivery with a private Herdr server and loopback Codex model."""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory

from codex_rollout_smoke import ROOT, Model, Smoke, wait_for

WAKE_ID = "h-wake-smoke"
MARKER = f"[source=agent-ops.handoff wake={WAKE_ID}]"
WRITER = """
import sys
sys.path.insert(0, sys.argv[1])
from agent_ops import handoffs

item = handoffs.add_handoff(
    handoffs.HandoffInput("oversee", "Wake smoke", sys.argv[3], inbox=True),
    receipt=sys.argv[2],
)
print(item.id)
"""


def report_state(smoke: Smoke, pane: str, session: str, state: str = "idle") -> None:
    smoke.run(
        "herdr",
        "pane",
        "report-agent",
        pane,
        "--source",
        "wake-smoke",
        "--agent",
        "codex",
        "--state",
        state,
        "--agent-session-id",
        session,
    )
    agent = json.loads(smoke.run("herdr", "agent", "get", pane))["result"]["agent"]
    assert agent["agent_status"] == state, agent


def user_messages(transcript: Path) -> list[str]:
    return [
        part["text"]
        for line in transcript.read_text(encoding="utf-8").splitlines()
        if (row := json.loads(line))["type"] == "response_item"
        and (message := row["payload"]).get("role") == "user"
        for part in message["content"]
        if part["type"] == "input_text"
    ]


def verify_follow_up(
    smoke: Smoke, cli: Path, pane: str, transcript: Path, session: str
) -> None:
    before = user_messages(transcript)
    add = (cli, "handoff", "add")
    delivery = (cli, "handoff", "deliver", "--division", "series-engine")
    config = smoke.root / "config/agent-ops/config.toml"
    config.parent.mkdir()
    config.write_text('[divisions.series-engine]\nshort = "se"\n', encoding="utf-8")
    smoke.run("herdr", "agent", "rename", pane, "ovr-se")
    dependency = smoke.run(
        *add, "agent-practice", "Runner investigation", "Check the runner"
    ).split()[1]
    follow_up = smoke.run(
        *add,
        "series-engine",
        "Review the suite blocker",
        "Check the runner receipt.",
        "--after",
        dependency,
    ).split()[1]
    status = smoke.run(cli, "divisions", "--report", "--refresh")
    assert f"wake on closure of {dependency} or after 30m" in status
    assert "Inbox newly queued: 0 notice(s)." in smoke.run(*delivery)
    smoke.run(
        cli,
        "brief",
        "add",
        "--division",
        "agent-practice",
        "--severity",
        "info",
        "--title",
        "Runner investigation result",
        "--summary",
        f"Closed handoff {dependency}. Completed the runner investigation.",
    )
    report_state(smoke, pane, session, "working")
    assert "Inbox newly queued: 1 notice(s)." in smoke.run(*delivery)
    report_state(smoke, pane, session)
    assert "Inbox newly queued: 0 notice(s)." in smoke.run(*delivery)
    receipt = smoke.run(
        cli, "handoff", "list", "--division", "series-engine", "--inbox", "--json"
    )
    (item,) = json.loads(receipt)["handoffs"]
    assert follow_up in item["message"]
    assert dependency in item["message"]
    assert item["delivered"] is None
    assert not (smoke.state / "prompts/wake-ovr-se.md").exists()
    assert user_messages(transcript) == before
    smoke.run("herdr", "agent", "rename", pane, "oversee")
    print(
        "Dependency brief queued one follow-up while working and preserved the transcript."
    )


def verify(smoke: Smoke, cli: Path) -> None:
    desk = json.loads(
        smoke.run(
            "herdr", "workspace", "create", "--cwd", smoke.work, "--label", "oversee"
        )
    )["result"]
    pane = desk["root_pane"]["pane_id"]
    smoke.launch(pane, "initial")
    smoke.wait_screen(pane, "receipt-initial", settled=True)
    (transcript,) = smoke.codex.glob("sessions/**/*.jsonl")
    session = json.loads(transcript.read_text(encoding="utf-8").splitlines()[0])[
        "payload"
    ]["id"]
    smoke.run("herdr", "agent", "rename", pane, "oversee")
    verify_follow_up(smoke, cli, pane, transcript, session)
    smoke.run("herdr", "pane", "send-text", pane, "owner-draft-one")
    smoke.wait_screen(pane, "\u203a owner-draft-one")
    report_state(smoke, pane, session)
    legacy_id = smoke.run(
        cli, "handoff", "add", "oversee", "Legacy wake", "Legacy handoff body"
    ).split()[1]
    config = smoke.root / "config/agent-ops/config.toml"
    original = config.read_text(encoding="utf-8")
    before = user_messages(transcript)
    for mode in ("legacy", "hold", "inbox"):
        if mode != "legacy":
            config.write_text(
                original
                + f'\n[inbox_cutover]\ndivision = "oversee"\nmode = "{mode}"\n',
                encoding="utf-8",
            )
        expected = 1 if mode == "legacy" else 0
        assert f"Inbox newly queued: {expected} notice(s)." in smoke.run(
            cli, "handoff", "deliver", "--division", "oversee"
        )
        rows = json.loads(
            smoke.run(cli, "handoff", "list", "--division", "oversee", "--json")
        )["handoffs"]
        assert (
            next(row for row in rows if row["id"] == legacy_id)["delivered"] is not None
        )
        assert "\u203a owner-draft-one" in smoke.screen(pane)
        assert user_messages(transcript) == before
    assert not (smoke.state / "prompts/wake-oversee.md").exists()
    smoke.run("herdr", "pane", "send-keys", pane, "enter")
    smoke.wait_screen(pane, "receipt-owner-draft-one", settled=True)
    assert user_messages(transcript)[-1] == "owner-draft-one"
    print(
        "Legacy, hold, and inbox modes kept the idle desk's draft and receipt intact."
    )

    smoke.run("herdr", "pane", "send-text", pane, "owner-draft-two")
    smoke.wait_screen(pane, "\u203a owner-draft-two")
    for _ in range(2):
        queued = smoke.run("python3", "-c", WRITER, cli.parent, WAKE_ID, MARKER)
        assert queued.strip() == WAKE_ID
        assert "Inbox newly queued: 0 notice(s)." in smoke.run(
            cli, "handoff", "deliver", "--division", "oversee"
        )
    unacked = (cli, "handoff", "list", "--division", "oversee", "--inbox", "--json")
    pending = json.loads(smoke.run(*unacked))["handoffs"]
    (item,) = (row for row in pending if row["id"] == WAKE_ID)
    (legacy_notice,) = (row for row in pending if legacy_id in row["message"])
    assert (item["id"], item["message"], item["delivered"]) == (WAKE_ID, MARKER, None)
    assert "\u203a owner-draft-two" in smoke.screen(pane)
    assert not any(MARKER in value for value in user_messages(transcript))
    smoke.run("herdr", "pane", "send-keys", pane, "enter")
    smoke.wait_screen(pane, "receipt-owner-draft-two", settled=True)
    agent = json.loads(smoke.run("herdr", "agent", "get", pane))["result"]["agent"]
    command = (
        "env",
        "AGENT_OPS_DIVISION=oversee",
        "HERDR_ENV=1",
        f"HERDR_WORKSPACE_ID={agent['workspace_id']}",
        f"HERDR_TAB_ID={agent['tab_id']}",
        f"HERDR_PANE_ID={pane}",
        cli,
        "handoff",
        "ack",
        WAKE_ID,
    )
    smoke.run(*command[:-1], legacy_notice["id"])
    first = json.loads(smoke.run(*command))["delivered"]
    assert first is not None
    assert json.loads(smoke.run(*command))["delivered"] == first
    assert json.loads(smoke.run(*unacked))["handoffs"] == []
    print(
        "Inbox retry kept one durable ID and one receiver receipt, with no PTY input."
    )

    smoke.run("herdr", "pane", "send-text", pane, "owner-draft-three")
    smoke.wait_screen(pane, "\u203a owner-draft-three")
    queue = ("codex", "queue", "--thread", session, "--message", MARKER)
    first_queue, duplicate = smoke.run(*queue), smoke.run(*queue)
    assert first_queue != duplicate
    assert "\u203a owner-draft-three" in smoke.screen(pane)
    assert MARKER not in user_messages(transcript)
    smoke.run("herdr", "pane", "send-keys", pane, "enter")
    wait_for(lambda: user_messages(transcript).count(MARKER) == 2, "queued turns")
    smoke.wait_screen(pane, f"receipt-{MARKER}", settled=True)
    assert user_messages(transcript)[-3:] == ["owner-draft-three", MARKER, MARKER]
    smoke.submit(pane, "/exit")
    smoke.wait_screen(pane, f"codex resume {session}")
    cold_wake = "[source=agent-ops.handoff wake=h-wake-cold]"
    smoke.run("codex", "queue", "--thread", session, "--message", cold_wake)
    smoke.launch(pane, "resume", session)
    smoke.wait_screen(pane, f"receipt-{cold_wake}", settled=True)
    assert user_messages(transcript).count(MARKER) == 2
    assert user_messages(transcript).count(cold_wake) == 1
    assert json.loads(smoke.run(*unacked))["handoffs"] == []
    print(
        "Native queue preserved owner input and resumed without replaying consumed entries."
    )
    print(
        "Repeating the same source marker and wake ID created two native queued turns."
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--agent-ops", type=Path, default=ROOT / "plugin/scripts/agent-ops"
    )
    parser.add_argument("--codex", type=Path, default=Path("/usr/bin/codex"))
    args = parser.parse_args()
    herdr = shutil.which("herdr")
    if herdr is None or not args.codex.is_file() or not args.agent_ops.is_file():
        parser.error("Provide the native Herdr, Codex, and Agent Ops executables.")
    with (
        TemporaryDirectory(prefix="ao-wake.") as folder,
        ThreadingHTTPServer(("127.0.0.1", 0), Model) as model,
    ):
        thread = threading.Thread(target=model.serve_forever, daemon=True)
        thread.start()
        smoke = Smoke(Path(folder), args.codex.resolve(), herdr, model.server_port)
        server = subprocess.Popen([herdr, "server"], env=smoke.env, cwd=smoke.work)
        try:
            wait_for(smoke.socket.is_socket, "the private Herdr server")
            verify(smoke, args.agent_ops.resolve())
        finally:
            server.terminate()
            server.wait(timeout=10)
            model.shutdown()
            thread.join(timeout=5)


if __name__ == "__main__":
    main()

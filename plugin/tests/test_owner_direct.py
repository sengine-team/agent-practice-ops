"""``--owner-said`` lets an interactive session act on the owner's direction."""

from __future__ import annotations

import json
import os
from typing import TYPE_CHECKING

import pytest
from agent_ops import (
    authority,
    briefs,
    cli,
    decision_authority,
    decision_records,
    decision_scan,
    decisions_cli,
    divisions,
    divisions_desk,
    handoffs,
    merge_holds,
    owner_direct,
    owner_direct_hosts,
    paths,
    runs,
)
from agent_ops.commands import CommandResult
from agent_ops.jsontypes import JsonObject, loads_object
from agent_ops.paths import events_file

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from agent_ops.commands import Runner

SAID = ("--owner-said", " release it ")


@pytest.fixture(autouse=True)
def _interactive(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ATTENDED", raising=False)
    monkeypatch.setenv("CLAUDE_CODE_ENTRYPOINT", "cli")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "s-owner")


def _directed() -> list[JsonObject]:
    if not events_file().exists():
        return []
    lines = events_file().read_text(encoding="utf-8").splitlines()
    found = [loads_object(line) for line in lines]
    return [e for e in found if e is not None and e.get("kind") == "owner-directed"]


def _hold() -> merge_holds.Hold:
    return merge_holds.add_hold(merge_holds.new_hold("d-1", "review", "owner"))


def test_owner_hold_releases_and_records_the_session(
    capsys: pytest.CaptureFixture[str],
) -> None:
    hold = _hold()
    assert cli.main(["hold", "release", hold.id]) == 1
    assert "--owner-said" in capsys.readouterr().err
    assert cli.main(["hold", "release", hold.id, *SAID]) == 0
    [done] = merge_holds.load_holds()
    assert done.released_by == "session s-owner"
    assert done.release_note == 'owner directed (session s-owner): "release it"'
    [event] = _directed()
    assert (event["owner_said"], event["session"]) == ("release it", "s-owner")


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("AGENT_OPS_DISPATCH_ID", "d-9"),
        ("AGENT_RUNS_UNIT", "u1"),
        ("AGENT_RUNS_RUN_ID", "r1"),
        ("AGENT_RUNS_MODE", "route"),
        ("AGENT_OPS_DIVISION", "demo"),
        ("CLAUDE_CODE_SESSION_ATTENDED", "0"),
        ("CLAUDE_CODE_ENTRYPOINT", "sdk-cli"),
        ("CLAUDE_CODE_SESSION_ID", ""),
    ],
)
def test_automated_callers_are_refused(
    name: str,
    value: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    hold = _hold()
    monkeypatch.setenv(name, value)
    assert cli.main(["hold", "release", hold.id, *SAID]) == 1
    assert "only for an interactive session" in capsys.readouterr().err
    assert merge_holds.load_holds()[0].released is None
    assert _directed() == []


def test_session_bound_to_a_live_run_is_refused(
    capsys: pytest.CaptureFixture[str],
) -> None:
    hold = _hold()
    with runs.locked_session("s-owner") as session:
        session.run_id = "r-overnight"
    assert cli.main(["hold", "release", hold.id, *SAID]) == 1
    assert "bound to run r-overnight" in capsys.readouterr().err


def test_blank_words_are_refused(capsys: pytest.CaptureFixture[str]) -> None:
    hold = _hold()
    assert cli.main(["hold", "release", hold.id, "--owner-said", "  "]) == 1
    assert "blank" in capsys.readouterr().err
    assert merge_holds.load_holds()[0].released is None


@pytest.mark.parametrize("action", ["done", "ack"])
def test_handoff_receipt_for_another_desk(
    action: str, capsys: pytest.CaptureFixture[str]
) -> None:
    item = handoffs.add_handoff(
        handoffs.HandoffInput("session:other", "Title", "Body", inbox=True)
    )
    assert cli.main(["handoff", action, item.id]) == 1
    assert "--owner-said" in capsys.readouterr().err
    assert cli.main(["handoff", action, item.id, *SAID]) == 0, capsys.readouterr()
    [event] = _directed()
    assert (event["action"], event["target"]) == (f"handoff {action}", item.id)


def test_withdraw_passes_the_workspace_label_guard(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _desk_herdr(monkeypatch, "projects")
    prior = briefs.add_brief(
        briefs.BriefInput("ap", "Old gate", "Old", "decision"), now=10
    )
    source = briefs.add_brief(
        briefs.BriefInput("ap", "Moved", f"Supersedes {prior.id}", "info"), now=11
    )
    row = JsonObject(prior.to_dict(), source="brief", kind="question", active=False)
    row["seen"] = prior.created
    divisions.write_json_list(decision_records.path_for_decisions(), [row])
    args = ["decisions", "withdraw", prior.id, "--superseded-by", source.id]
    assert cli.main([*args, "--preview"]) == 1
    assert "--owner-said" in capsys.readouterr().err
    assert cli.main([*args, "--preview", *SAID]) == 0
    preview = loads_object(capsys.readouterr().out)
    assert preview is not None
    assert _directed() == []
    assert cli.main([*args, "--expected", str(preview["expected"]), *SAID]) == 0
    [closed] = decision_records.list_decisions()
    receipt = closed["withdrawal"]
    assert isinstance(receipt, JsonObject)
    assert (receipt["by"], receipt["owner_said"]) == ("session s-owner", "release it")


def test_qualify_and_answer_never_name_a_desk_as_recorder(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _desk_herdr(monkeypatch, "projects")
    ask = briefs.add_brief(briefs.BriefInput("ap", "Pick", "A or B", "decision"))
    grounds = ("--basis=owner-choice", "--source=s", "--expert=Lead")
    grounds += ("--action=Act", "--consequence=Effect", "--recommendation=A")
    assert cli.main(["decisions", "qualify", ask.id, *grounds]) == 1
    assert cli.main(["decisions", "qualify", ask.id, *grounds, *SAID]) == 0
    answer = ["decisions", "answer", ask.id, "A", "--evidence", "said in chat"]
    assert cli.main([*answer, *SAID]) == 0, capsys.readouterr().err
    [row] = decision_records.list_decisions()
    stamp = row["approval"]
    assert isinstance(stamp, JsonObject)
    assert (stamp["by"], stamp["owner_said"]) == ("session s-owner", "release it")
    assert cli.main([*answer, *SAID]) == 0
    assert [e["action"] for e in _directed()] == [
        "decisions qualify",
        "decisions answer",
    ]


def test_integrator_reset_takes_the_owners_words(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert cli.main(["integrator", "reset", "r-none"]) == 1
    assert "--owner-said" in capsys.readouterr().err
    assert cli.main(["integrator", "reset", "r-none", *SAID]) == 1
    assert "No run r-none" in capsys.readouterr().err


def _desk_herdr(
    monkeypatch: pytest.MonkeyPatch, label: str, *, name: str = "", fails: bool = False
) -> None:
    """Put the caller in pane ``w1:p1`` of a fake Herdr workspace."""
    pane = {"pane_id": "w1:p1", "workspace_id": "w1", "name": name}
    replies: dict[str, object] = {
        "pane": {"result": {"pane": pane}},
        "workspace": {"result": {"workspace": {"workspace_id": "w1", "label": label}}},
        "agent": {"result": {"agents": [pane]}},
    }

    def run(args: Sequence[str]) -> CommandResult:
        return CommandResult(int(fails), json.dumps(replies[args[0]]))

    def make(_program: str, **_options: object) -> Runner:
        return run

    monkeypatch.setattr(divisions_desk, "make_runner", make)
    monkeypatch.setenv("HERDR_ENV", "1")
    monkeypatch.setenv("HERDR_WORKSPACE_ID", "w1")
    monkeypatch.setenv("HERDR_PANE_ID", "w1:p1")


def test_interactive_claude_in_an_ordinary_herdr_pane_is_accepted(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _desk_herdr(monkeypatch, "projects")
    hold = _hold()
    assert cli.main(["hold", "release", hold.id, *SAID]) == 0, capsys.readouterr().err


@pytest.mark.parametrize(
    ("label", "name", "fails"),
    [
        ("oversee", "", False),
        ("demo:ovr", "", False),
        ("demo:ao", "", False),
        ("projects", "ovr-demo", False),
        ("projects", "", True),
    ],
)
def test_restored_desk_without_launch_environment_is_refused(
    label: str,
    name: str,
    *,
    fails: bool,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _desk_herdr(monkeypatch, label, name=name, fails=fails)
    hold = _hold()
    assert cli.main(["hold", "release", hold.id, *SAID]) == 1
    assert "only for an interactive session" in capsys.readouterr().err
    assert merge_holds.load_holds()[0].released is None


def _codex(monkeypatch: pytest.MonkeyPatch, home: Path, source: str) -> None:
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID")
    monkeypatch.setenv("CODEX_THREAD_ID", "t-1")
    monkeypatch.setenv("CODEX_HOME", str(home))
    folder = home / "sessions" / "2026" / "12" / "22"
    folder.mkdir(parents=True)
    originator = "codex-tui" if source == "cli" else "codex_exec"
    payload = {"originator": originator, "source": source}
    _ = (folder / "rollout-x-t-1.jsonl").write_text(
        json.dumps({"type": "session_meta", "payload": payload}) + "\n",
        encoding="utf-8",
    )


@pytest.mark.parametrize(("source", "code"), [("cli", 0), ("exec", 1)])
def test_only_an_interactive_codex_thread_is_accepted(
    source: str,
    code: int,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(owner_direct_hosts, "PROC_ROOT", tmp_path / "no-proc")
    _codex(monkeypatch, tmp_path / "codex", source)
    assert cli.main(["hold", "release", _hold().id, *SAID]) == code


@pytest.mark.parametrize("command", [b"exec\0resume\0t-1", b"app-server"])
def test_an_interactive_thread_under_exec_or_the_shared_daemon_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: bytes
) -> None:
    proc = tmp_path / "proc" / str(os.getppid())
    proc.mkdir(parents=True)
    _ = (proc / "cmdline").write_bytes(b"/usr/bin/codex\0" + command + b"\0")
    _ = (proc / "stat").write_text(f"{os.getppid()} (codex) S 1 0", encoding="utf-8")
    monkeypatch.setattr(owner_direct_hosts, "PROC_ROOT", tmp_path / "proc")
    _codex(monkeypatch, tmp_path / "codex", "cli")
    assert cli.main(["hold", "release", _hold().id, *SAID]) == 1


def test_interactive_antigravity_session_is_accepted(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID")
    monkeypatch.delenv("CLAUDE_CODE_ENTRYPOINT")
    monkeypatch.setenv("ANTIGRAVITY_CONVERSATION_ID", "agy-owner-1")
    hold = _hold()
    assert cli.main(["hold", "release", hold.id, *SAID]) == 0, capsys.readouterr().err
    [done] = merge_holds.load_holds()
    assert done.released_by == "session agy-owner-1"
    assert done.release_note == 'owner directed (session agy-owner-1): "release it"'
    [event] = _directed()
    assert (event["owner_said"], event["session"]) == ("release it", "agy-owner-1")


def test_unreadable_session_file_is_refused(
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = paths.session_file("s-owner")
    path.parent.mkdir(parents=True, exist_ok=True)
    _ = path.write_text("not json", encoding="utf-8")
    assert cli.main(["hold", "release", _hold().id, *SAID]) == 1
    assert "unreadable state file" in capsys.readouterr().err


def test_local_disposition_keeps_the_lead_class_and_names_the_session() -> None:
    receipt = authority.receipt("sprawl-within-remit", "lead", "demo", "b-1", 1.0)
    owner_direct.attribute(receipt, owner_direct.OwnerDirection("go", "s-owner"))
    assert (receipt["tier"], receipt["by"]) == ("lead", "session s-owner")


def test_would_refuse_event_names_the_directed_session() -> None:
    seen: dict[str, object] = {}

    def log(_kind: str, **fields: object) -> None:
        seen.update(fields)

    grant = authority.load_table()["owner-choice"]
    provenance = JsonObject(basis="owner-record", disposition="authorized-route")
    said = owner_direct.OwnerDirection("go", "s-owner")
    assert decision_authority.qualify_note(log, "q-1", grant, provenance, said)
    assert (seen["by"], seen["caller"]) == ("session s-owner", "worker")


@pytest.mark.parametrize("action", ["done", "ack"])
def test_repeated_receipt_is_not_logged_again(action: str) -> None:
    item = handoffs.add_handoff(
        handoffs.HandoffInput("session:other", "Title", "Body", inbox=True)
    )
    for _ in range(2):
        assert cli.main(["handoff", action, item.id, *SAID]) == 0
    assert len(_directed()) == 1


def test_repeated_batch_ack_is_not_logged(
    capsys: pytest.CaptureFixture[str],
) -> None:
    _ = handoffs.add_handoff(
        handoffs.HandoffInput("session:other", "Title", "Body", inbox=True)
    )
    batch = ["handoff", "ack", "--all", "--division", "session:other", *SAID]
    for _ in range(2):
        assert cli.main(batch) == 0, capsys.readouterr().err
    assert len(_directed()) == 1


def test_empty_reopen_is_not_logged(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _desk_herdr(monkeypatch, "projects")
    config = divisions.config_path()
    config.parent.mkdir(parents=True, exist_ok=True)
    _ = config.write_text('[divisions.ap]\nshort = "ap"\n', encoding="utf-8")
    assert cli.main(["decisions", "reopen", "--desk", "ap", *SAID]) == 0
    assert _directed() == []


@pytest.mark.parametrize("tabled", [False, True])
def test_only_the_stored_record_closes_a_notice(
    tabled: bool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    item = handoffs.add_handoff(
        handoffs.HandoffInput("ap", "Look", "Body", decision_notice="review"),
        receipt="h-q-1-review",
    )
    row = JsonObject(id="q-1", pane="w1:p1", review_receipt=item.id)
    if tabled:
        row["tabled"] = 1.0
    divisions.write_json_list(decision_records.path_for_decisions(), [row])
    hidden = decision_scan.Snapshot(
        (), frozenset({"w1:p1"}), frozenset(), JsonObject(), frozenset()
    )

    def collect(*_args: object, **_options: object) -> decision_scan.Snapshot:
        return hidden

    monkeypatch.setattr(decision_scan, "collect", collect)
    state = decisions_cli.inspection_notice_state(item, 2.0)
    assert state == ("stale" if tabled else "unavailable")


def test_local_refusal_without_the_option_omits_the_desk_refusal(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("HERDR_WORKSPACE_ID", "w-elsewhere")
    args = ["decisions", "local", "q-none", "b-none", "--scope", "expired-monitor"]
    assert cli.main(args) == 1
    assert capsys.readouterr().err.strip().endswith("or a matching Sprawl grant.")

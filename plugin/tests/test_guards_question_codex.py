"""Replay the Codex 0.177.3 request_user_input payload captured in a scratch CODEX_HOME.

Codex fires PreToolUse for ``request_user_input``, honors a deny, and preserves
the hidden decision ID in ``questions[].id``. Codex starts in observe mode
under its own ``owner_question_codex`` key.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from agent_ops import decision_records, divisions, guards_question, hosts, paths

if TYPE_CHECKING:
    from collections.abc import Mapping

LEADER = {"AGENT_RUNS_MODE": "route", "AGENT_OPS_DIVISION": "ap"}
STAFF = {"AGENT_RUNS_MODE": "route"}
WORKER = {"AGENT_RUNS_MODE": "route", "AGENT_OPS_DISPATCH_ID": "d-proof"}
OWNER_CLASS = "destructive-delete"
FIXTURE = (
    Path(__file__).parent / "fixtures" / "codex-0.177.3-pre-request-user-input.json"
)


@pytest.fixture(autouse=True)
def _homes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))


def _call() -> hosts.HookInput:
    payload: dict[str, object] = json.loads(FIXTURE.read_text(encoding="utf-8"))
    return hosts.parse("codex", payload, "PreToolUse")


def _events() -> list[dict[str, object]]:
    path = paths.events_file()
    if not path.exists():
        return []
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    return [r for r in rows if str(r["kind"]).startswith("guard-")]


def _set_mode(**modes: str) -> None:
    path = paths.config_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    body = "".join(f'{k} = "{v}"\n' for k, v in modes.items())
    _ = path.write_text(f"[guards]\n{body}")


def _decision(ident: str = "d-proof-1") -> None:
    prov = {
        "basis": "reserved-action",
        "expert": "e",
        "source": "s",
        "action": "a",
        "consequence": "c",
        "recommendation": "r",
        "lead_review": "l",
        "authority": "t",
        "equivalent_route": "none",
        "disposition": "owner-required",
        "class": OWNER_CLASS,
    }
    row: dict[str, object] = {
        "id": ident,
        "kind": "question",
        "provenance": prov,
        "active": True,
    }
    path = decision_records.path_for_decisions()
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = [*decision_records.list_decisions(), row]
    divisions.write_json_list(path, [dict(r) for r in rows])


def _reason(
    environ: Mapping[str, str],
    tool_input: Mapping[str, object] | None = None,
) -> str:
    call = _call()
    return guards_question.owner_question_reason(
        "codex",
        environ,
        call.tool,
        call.tool_input if tool_input is None else tool_input,
    )


def test_codex_payload_names_question_tool_and_carries_hidden_id() -> None:
    call = _call()
    assert call.name == "PreToolUse"
    assert call.tool == "request_user_input"
    questions = call.tool_input["questions"]
    assert isinstance(questions, list)
    assert questions[0]["id"] == "agent-ops-decision:d-proof-1"


def test_only_proven_codex_schema_has_an_id_adapter() -> None:
    assert "codex" in guards_question.QUESTION_TOOLS
    assert "codex" in guards_question.UNCOVERED_HOSTS
    assert guards_question.QUESTION_TOOLS["codex"] == _call().tool


@pytest.mark.parametrize("environ", [LEADER, STAFF])
def test_codex_qualified_owner_question_is_allowed(
    environ: Mapping[str, str],
) -> None:
    _decision("d-proof-1")
    _set_mode(owner_question_codex="enforce")
    assert _reason(environ) == ""
    assert _events() == []


def test_codex_unqualified_question_is_observed_by_default() -> None:
    _set_mode(owner_question="enforce")
    assert _reason(LEADER) == ""
    [event] = _events()
    assert event["kind"] == "guard-would-deny"
    assert event["code"] == "qualification"
    assert event["host"] == "codex"


def test_codex_missing_id_names_questions_id_field_when_enforced() -> None:
    _set_mode(owner_question="observe", owner_question_codex="enforce")
    reason = _reason(LEADER, {"questions": [{"id": "drink", "question": "Tea?"}]})
    assert "questions[].id" in reason
    assert "no decision IDs" in reason
    assert [e["kind"] for e in _events()] == ["guard-deny"]


def test_codex_worker_is_observed_by_default_and_refused_when_enforced() -> None:
    _set_mode(owner_question="enforce")
    assert _reason(WORKER) == ""
    assert [e["kind"] for e in _events()] == ["guard-would-deny"]

    _set_mode(owner_question="observe", owner_question_codex="enforce")
    assert "file a decision brief" in _reason(WORKER)
    assert [e["kind"] for e in _events()] == ["guard-would-deny", "guard-deny"]


def test_codex_off_key_is_silent() -> None:
    _set_mode(owner_question_codex="off")
    assert _reason(WORKER) == ""
    assert _events() == []


def test_codex_interactive_tab_is_exempt() -> None:
    _set_mode(owner_question_codex="enforce")
    assert _reason({**WORKER, "AGENT_OPS_INTERACTIVE": "1"}) == ""
    assert _events() == []


@pytest.mark.parametrize(
    ("host", "tool"),
    [
        ("codex", "request_user_input_async"),
        ("agy", "ask_question"),
        ("grok", "ask_user_question"),
    ],
)
def test_route_without_visible_id(host: str, tool: str) -> None:
    _set_mode(owner_question_route="enforce")
    reason = guards_question.owner_question_reason(
        host, LEADER, tool, {"title": "agent-ops-decision:fake"}
    )
    assert "route-question" in reason
    assert guards_question.owner_question_reason(host, {}, tool, {}) == ""


def test_route_verifies_revision_and_reuses_handoff(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from agent_ops import decision_choices, decisions_cli, handoffs

    _decision()
    rows = decision_records.list_decisions()
    decision_choices.record(rows[0], [("yes", "Yes"), ("no", "No")])
    revision = str(rows[0]["staff_choice_revision"])
    divisions.write_json_list(
        decision_records.path_for_decisions(), [dict(r) for r in rows]
    )
    monkeypatch.setattr(
        decisions_cli, "_verified_id", lambda key, *_args, **_kwargs: key
    )
    monkeypatch.setattr(divisions, "require_orchestrator", lambda _env: None)
    with pytest.raises(ValueError, match="revision"):
        decisions_cli.route_question("d-proof-1", "stale", 10)
    for now in (11, 12):
        assert "pending" in decisions_cli.route_question("d-proof-1", revision, now)
    [notice] = handoffs.list_handoffs("oversee", inbox=True)
    assert revision in notice.message
    assert "answer" not in decision_records.list_decisions()[0]


@pytest.mark.parametrize(
    ("host", "tool"),
    [
        ("codex", "request_user_input_async"),
        ("codex", "functions.request_user_input_async"),
        ("codex", "message_user.request_user_input"),
        ("codex", "message_user__request_user_input"),
        ("agy", "ask_question"),
    ],
)
def test_routed_worker_observed_without_native_carrier(host: str, tool: str) -> None:
    """Synthetic replay only. A caller-supplied ID cannot bypass worker routing."""
    payload = {"questions": [{"id": "agent-ops-decision:d-proof-1"}]}
    assert guards_question.owner_question_reason(host, WORKER, tool, payload) == ""
    [event] = _events()
    assert event["kind"] == "guard-would-deny"
    assert (event["host"], event["code"]) == (host, "worker")
    assert host in guards_question.UNCOVERED_HOSTS

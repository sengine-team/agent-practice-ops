"""Replay ask_user_question payloads captured in scratch Grok homes.

Grok 1.0.100 dropped ``metadata.source``, so no decision ID reached PreToolUse.
Grok 2.0.25 keeps ``questions[].id``, but whether that ID stays off screen is
unproven. Until it is, leaders and staff are routed to the decision queue under
``owner_question_route`` and workers are checked under ``owner_question_grok``.
Both keys start in observe.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from agent_ops import guards_question, hosts, paths

LEADER = {"AGENT_RUNS_MODE": "route", "AGENT_OPS_DIVISION": "ap"}
STAFF = {"AGENT_RUNS_MODE": "route"}
WORKER = {"AGENT_RUNS_MODE": "route", "AGENT_OPS_DISPATCH_ID": "d-proof"}
FIXTURE = Path(__file__).parent / "fixtures" / "grok-1.0.100-pre-ask-user-question.json"


@pytest.fixture(autouse=True)
def _homes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))


def _call() -> hosts.HookInput:
    payload: dict[str, object] = json.loads(FIXTURE.read_text(encoding="utf-8"))
    return hosts.parse("grok", payload, "PreToolUse")


def test_grok_payload_names_the_question_tool() -> None:
    call = _call()
    assert call.name == "PreToolUse"
    assert call.tool == "ask_user_question"
    assert "questions" in call.tool_input


def test_grok_payload_carries_no_hidden_decision_id() -> None:
    call = _call()
    assert "metadata" not in call.tool_input
    assert "agent-ops-decision:" not in json.dumps(dict(call.tool_input))


def _events() -> list[dict[str, object]]:
    path = paths.events_file()
    if not path.exists():
        return []
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    return [r for r in rows if str(r["kind"]).startswith("guard-")]


def _reason(environ: dict[str, str]) -> str:
    call = _call()
    return guards_question.owner_question_reason(
        "grok", environ, call.tool, call.tool_input
    )


def _set_mode(**modes: str) -> None:
    path = paths.config_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    body = "".join(f'{k} = "{v}"\n' for k, v in modes.items())
    _ = path.write_text(f"[guards]\n{body}")


def test_grok_stays_listed_uncovered_for_leaders() -> None:
    assert "grok" in guards_question.UNCOVERED_HOSTS
    assert "grok" not in guards_question.QUESTION_TOOLS
    assert guards_question.WORKER_ONLY_TOOLS["grok"] == _call().tool


@pytest.mark.parametrize("environ", [LEADER, STAFF])
def test_grok_leader_and_staff_observe_route_separately(
    environ: dict[str, str],
) -> None:
    _set_mode(owner_question="enforce", owner_question_grok="enforce")
    assert _reason(environ) == ""
    assert [event["code"] for event in _events()] == ["route"]


def test_grok_worker_is_observed_by_default() -> None:
    _set_mode(owner_question="enforce")
    assert _reason(WORKER) == ""
    [event] = _events()
    assert event["kind"] == "guard-would-deny"
    assert event["code"] == "worker"
    assert event["host"] == "grok"


def test_grok_worker_is_refused_when_its_own_key_enforces() -> None:
    _set_mode(owner_question="observe", owner_question_grok="enforce")
    assert "file a decision brief" in _reason(WORKER)
    assert [e["kind"] for e in _events()] == ["guard-deny"]


def test_grok_off_key_is_silent() -> None:
    _set_mode(owner_question_grok="off")
    assert _reason(WORKER) == ""
    assert _events() == []


def test_grok_interactive_worker_tab_is_exempt() -> None:
    assert _reason({**WORKER, "AGENT_OPS_INTERACTIVE": "1"}) == ""
    assert _events() == []


def test_grok_2_keeps_an_id_but_leaders_still_route() -> None:
    fixture = FIXTURE.with_name("grok-2.0.25-pre-ask-user-question.json")
    call = hosts.parse("grok", json.loads(fixture.read_text()), "PreToolUse")
    assert "agent-ops-decision:d-proof" in json.dumps(dict(call.tool_input))
    _set_mode(owner_question_route="enforce")
    assert "route-question" in guards_question.owner_question_reason(
        "grok", LEADER, call.tool, call.tool_input
    )

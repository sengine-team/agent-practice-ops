"""Determinism guards: owner questions and ready-work acknowledgments."""

from __future__ import annotations

import json
import subprocess
import time
from argparse import Namespace
from typing import TYPE_CHECKING

import pytest
from agent_ops import (
    decision_records,
    desk_ready,
    dispatch_worktree_store,
    divisions,
    garden_scan,
    guards,
    handoff_reminders,
    hook,
    merge_holds,
    paths,
)
from agent_ops.dispatch_worktree_store import DispatchWorktree
from agent_ops.handoff_records import Handoff

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

LEADER = {"AGENT_RUNS_MODE": "route", "AGENT_OPS_DIVISION": "ap"}
STAFF = {"AGENT_RUNS_MODE": "route"}
WORKER = {"AGENT_RUNS_MODE": "route", "AGENT_OPS_DISPATCH_ID": "d-1"}
OWNER_CLASS = "destructive-delete"
LEAD_CLASS = "sprawl-within-remit"


@pytest.fixture(autouse=True)
def _config_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))


def _set_mode(guard: str, mode: str) -> None:
    path = paths.config_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    _ = path.write_text(f'[guards]\n{guard} = "{mode}"\n')


def _kinds() -> list[dict[str, object]]:
    path = paths.events_file()
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines()]


def _guard_events() -> list[str]:
    return [str(e["kind"]) for e in _kinds() if str(e["kind"]).startswith("guard-")]


def _decision(
    ident: str = "q-1",
    *,
    disposition: str = "owner-required",
    cls: str = OWNER_CLASS,
    answered: bool = False,
) -> None:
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
        "disposition": disposition,
        "class": cls,
    }
    row: dict[str, object] = {"id": ident, "kind": "question", "provenance": prov}
    if answered:
        row["answer"] = "yes"
    path = decision_records.path_for_decisions()
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = [*decision_records.list_decisions(), row]
    divisions.write_json_list(path, [dict(r) for r in rows])


def _ask(env: Mapping[str, str], source: object = "agent-ops-decision:q-1") -> str:
    tool_input: dict[str, object] = {"questions": [{"question": "Delete?"}]}
    if source is not None:
        tool_input["metadata"] = {"source": source}
    return guards.owner_question_reason("claude", env, "AskUserQuestion", tool_input)


# ---------------------------------------------------------------- Guard 1


@pytest.mark.parametrize("env", [LEADER, STAFF])
def test_owner_question_allowed_for_owner_tier_owner_required(
    env: Mapping[str, str],
) -> None:
    _decision()
    assert _ask(env) == ""


@pytest.mark.parametrize(
    ("setup", "source", "needle"),
    [
        ({}, None, "no decision IDs"),
        ({}, "agent-ops-decision:q-1 agent-ops-decision:q-2", "2 decision IDs"),
        ({}, "agent-ops-decision:q-9", "no decision record q-9"),
        ({"disposition": "division-review"}, "agent-ops-decision:q-1", "lead"),
        ({"cls": LEAD_CLASS}, "agent-ops-decision:q-1", "lead tier"),
        ({"cls": "no-such-class"}, "agent-ops-decision:q-1", "not in approval"),
        ({"answered": True}, "agent-ops-decision:q-1", "already answered"),
    ],
)
def test_owner_question_refusals(
    setup: dict[str, object], source: object, needle: str
) -> None:
    _decision(**setup)  # pyright: ignore[reportArgumentType]
    reason = _ask(LEADER, source)
    assert needle in reason
    assert _guard_events() == ["guard-deny"]


def test_owner_question_needs_owner_required_disposition() -> None:
    _decision(disposition="authorized-route")
    assert "lead" in _ask(LEADER)


def test_worker_is_always_refused() -> None:
    _decision()
    assert "file a decision brief" in _ask(WORKER)


@pytest.mark.parametrize(
    "env",
    [
        {**WORKER, "AGENT_OPS_INTERACTIVE": "1"},
        {"AGENT_OPS_CHAT_SUBJECT": "x", "AGENT_RUNS_MODE": "route"},
        {},
    ],
)
def test_interactive_chat_and_independent_sessions_are_exempt(
    env: Mapping[str, str],
) -> None:
    assert _ask(env, None) == ""
    assert _guard_events() == []


def test_other_tools_and_uncovered_hosts_pass() -> None:
    assert guards.owner_question_reason("claude", LEADER, "Bash", {}) == ""
    assert guards.owner_question_reason("codex", LEADER, "AskUserQuestion", {}) == ""


def test_observe_mode_allows_and_logs() -> None:
    _set_mode("owner_question", "observe")
    assert _ask(LEADER, None) == ""
    assert _guard_events() == ["guard-would-deny"]


def test_off_mode_allows_silently() -> None:
    _set_mode("owner_question", "off")
    assert _ask(LEADER, None) == ""
    assert _guard_events() == []


def test_unreadable_store_refuses_and_logs_error() -> None:
    path = decision_records.path_for_decisions()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.mkdir()  # a directory where the store file belongs
    reason = _ask(LEADER)
    assert reason
    assert _guard_events() == ["guard-error"]


def test_hook_denies_unqualified_question_but_not_bash(tmp_path: Path) -> None:
    def call(tool: str, tool_input: dict[str, object]) -> str:
        payload: dict[str, object] = {
            "session_id": "leader",
            "cwd": str(tmp_path),
            "tool_name": tool,
            "tool_input": tool_input,
        }
        return hook.handle("claude", "PreToolUse", payload, environ=LEADER, now=2)

    reply = call("AskUserQuestion", {"questions": [{"question": "Delete?"}]})
    assert "decision ID" in reply
    assert json.loads(reply)["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert call("Bash", {"command": "ls"}) == ""


# ---------------------------------------------------------------- Guard 2

DIV = "ap"


def _git(cwd: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-C", str(cwd), *args], capture_output=True, text=True, check=True
    )
    return done.stdout.strip()


def _repo(tmp_path: Path) -> tuple[Path, str]:
    repo = tmp_path / "repo"
    repo.mkdir()
    _ = _git(repo, "init", "-q", "-b", "master")
    _ = _git(repo, "config", "user.email", "t@example.invalid")
    _ = _git(repo, "config", "user.name", "t")
    _ = (repo / "a.py").write_text("a\n")
    _ = (repo / "b.py").write_text("b\n")
    _ = _git(repo, "add", ".")
    _ = _git(repo, "commit", "-qm", "base")
    return repo, _git(repo, "rev-parse", "HEAD")


def _dispatch(
    tmp_path: Path,
    ident: str,
    task: str,
    *,
    status: str = "active",
    division: str = DIV,
    edit: str = "",
) -> DispatchWorktree:
    repo, base = (
        _repo(tmp_path) if not (tmp_path / "repo").exists() else (tmp_path / "repo", "")
    )
    base = base or _git(repo, "rev-parse", "master")
    wt = tmp_path / f"wt-{ident}"
    _ = _git(repo, "worktree", "add", "-q", "-b", f"dispatch/{ident}", str(wt), base)
    if edit:
        _ = (wt / edit).write_text("changed\n")
    rec = DispatchWorktree(
        ident,
        division,
        str(repo),
        str(wt),
        f"dispatch/{ident}",
        base,
        f"agent-{ident}",
        time.time(),
        status,  # pyright: ignore[reportArgumentType]
    )
    dispatch_worktree_store.upsert_record(rec)
    prompts = dispatch_worktree_store.state_root() / "prompts"
    prompts.mkdir(parents=True, exist_ok=True)
    _ = (prompts / f"dispatch-{ident}.md").write_text(task)
    return rec


def _notice(items: list[str], fp: str = "abc123def456") -> Handoff:
    body = (
        f"{desk_ready.READY_WORK_MARK} [{fp}] for division `{DIV}`: x. "
        f"To cover this check, use `ready-work:{DIV}:{fp}` as a line."
        f"\nReady item IDs: {json.dumps({'items': items})}"
    )
    return Handoff(
        division=DIV, title="ready", message=body, inbox=True, id="h-n1", created=1.0
    )


def _ev(
    dispatched: tuple[str, ...] = (), holds: tuple[str, ...] = ()
) -> guards.AckEvidence:
    return guards.AckEvidence(dispatched, holds)


def test_non_ready_notice_is_unchanged() -> None:
    item = Handoff(division=DIV, title="t", message="hello", id="h-2", created=1.0)
    assert guards.ready_ack_refusal(item, _ev()) == ""
    assert _guard_events() == []


def test_ready_check_without_evidence_is_refused() -> None:
    reason = guards.ready_ack_refusal(_notice(["handoff h-77"]), _ev())
    assert "handoff h-77" in reason
    assert "--dispatched" in reason
    assert _guard_events() == ["guard-deny"]


def test_cited_dispatch_naming_the_item_covers_it(tmp_path: Path) -> None:
    _ = _dispatch(tmp_path, "d-a", "Do handoff h-77 now")
    assert guards.ready_ack_refusal(_notice(["handoff h-77"]), _ev(("d-a",))) == ""


@pytest.mark.parametrize(
    ("kwargs", "task"),
    [
        ({"status": "merged"}, "h-77"),
        ({}, "unrelated task h-770"),
        ({"division": "other"}, "h-77"),
    ],
)
def test_dispatch_refusals(tmp_path: Path, kwargs: dict[str, str], task: str) -> None:
    _ = _dispatch(tmp_path, "d-a", task, **kwargs)  # pyright: ignore[reportArgumentType]
    assert guards.ready_ack_refusal(_notice(["handoff h-77"]), _ev(("d-a",)))


def test_dispatch_started_before_the_notice_is_accepted(tmp_path: Path) -> None:
    rec = _dispatch(tmp_path, "d-a", "h-77")
    dispatch_worktree_store.upsert_record(
        DispatchWorktree(**{**rec.__dict__, "created_at": 1.0})
    )
    assert guards.ready_ack_refusal(_notice(["handoff h-77"]), _ev(("d-a",))) == ""


def _hold(key: str, files: str, items: str = "h-88") -> merge_holds.Hold:
    detail = f"files: {files}\nitems: {items}"
    hold = merge_holds.new_hold(key, "same files", "lead", detail=detail)
    return merge_holds.add_hold(hold)


def test_exact_file_hold_covers_item(tmp_path: Path) -> None:
    _ = _dispatch(tmp_path, "d-a", "h-77", edit="a.py")
    hold = _hold("d-a", "a.py")
    reason = guards.ready_ack_refusal(_notice(["handoff h-88"]), _ev(holds=(hold.id,)))
    assert reason == ""


def test_hold_listing_a_file_the_dispatch_does_not_change_is_refused(
    tmp_path: Path,
) -> None:
    _ = _dispatch(tmp_path, "d-a", "h-77", edit="a.py")
    hold = _hold("d-a", "a.py b.py")
    reason = guards.ready_ack_refusal(_notice(["handoff h-88"]), _ev(holds=(hold.id,)))
    assert "b.py" in reason


def test_released_hold_is_refused(tmp_path: Path) -> None:
    _ = _dispatch(tmp_path, "d-a", "h-77", edit="a.py")
    hold = _hold("d-a", "a.py")
    path = merge_holds.store_path(None)
    rows = json.loads(path.read_text())
    rows[0]["released"] = 5.0
    _ = path.write_text(json.dumps(rows))
    reason = guards.ready_ack_refusal(_notice(["handoff h-88"]), _ev(holds=(hold.id,)))
    assert "not open" in reason


def test_existing_whole_check_key_still_covers() -> None:
    _ = merge_holds.add_hold(
        merge_holds.new_hold(f"ready-work:{DIV}:abc123def456", "owner", "owner")
    )
    assert guards.ready_ack_refusal(_notice(["handoff h-77"]), _ev()) == ""


def test_git_failure_refuses_and_logs_error(tmp_path: Path) -> None:
    _ = _dispatch(tmp_path, "d-a", "h-77", edit="a.py")
    hold = _hold("d-a", "a.py")

    def broken(_args: object) -> object:
        from agent_ops.commands import CommandResult

        return CommandResult(128, "", "fatal")

    reason = guards.ready_ack_refusal(
        _notice(["handoff h-88"]),
        _ev(holds=(hold.id,)),
        git=broken,  # pyright: ignore[reportArgumentType]
    )
    assert "could not be read" in reason
    assert _guard_events() == ["guard-error"]


def test_batch_ack_skips_uncovered_check_and_exits_1(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(handoff_reminders, "owns_handoff", lambda _d: True)
    plain = Handoff(division=DIV, title="t", message="hi", id="h-ok", created=1.0)
    acked: list[str] = []

    def ack(item: Handoff) -> Handoff:
        acked.append(item.id)
        return item

    args = Namespace(
        ids=[], new_only=True, all_inbox=False, division=DIV, dispatched=[], hold=[]
    )
    code, payload, error = handoff_reminders.run_ack(
        args,
        select_fn=lambda _d, _n: (DIV, [plain, _notice(["handoff h-77"])]),
        ack_item_fn=ack,
        ack_id_fn=lambda _h: None,
    )
    assert (code, acked, error) == (1, ["h-ok"], "")
    assert payload == {"acknowledged": [plain.to_dict()], "count": 1}
    assert "skipped h-n1" in capsys.readouterr().err


def test_ack_flags_reach_the_evidence() -> None:
    args = Namespace(dispatched=["d-a"], hold=["mh-1", "mh-2"])
    assert guards.evidence_from(args) == _ev(("d-a",), ("mh-1", "mh-2"))


def test_single_id_ack_refuses_uncovered_check_before_acking(
    capsys: pytest.CaptureFixture[str],
) -> None:
    notice = _notice(["handoff h-77"])
    acked: list[str] = []

    def ack(hid: str) -> Handoff:
        acked.append(hid)
        return notice

    run = guards.guard_ack_id(ack, Namespace(dispatched=[], hold=[]), lambda _h: notice)
    assert run("h-n1") is None
    assert acked == []
    assert "not acknowledged" in capsys.readouterr().err


# ---------------------------------------------------------------- Guard 4


def test_garden_counts_guard_events_per_division(tmp_path: Path) -> None:
    events = tmp_path / "events.jsonl"
    rows = [
        {
            "ts": 10,
            "kind": "guard-deny",
            "guard": "owner_question",
            "code": "worker",
            "division": "ap",
        },
        {
            "ts": 11,
            "kind": "guard-deny",
            "guard": "owner_question",
            "code": "worker",
            "division": "ap",
        },
        {
            "ts": 12,
            "kind": "guard-would-deny",
            "guard": "ready_ack",
            "code": "uncovered",
            "division": "pd",
        },
        {
            "ts": 13,
            "kind": "guard-error",
            "guard": "ready_ack",
            "code": "error",
            "division": "pd",
        },
        {"ts": 1, "kind": "guard-deny", "guard": "old", "code": "x", "division": "ap"},
    ]
    _ = events.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    lines = garden_scan.scan_events(events, cutoff=5)
    assert "events: guard-deny [ap] owner_question/worker x2" in lines
    assert "events: guard-would-deny [pd] ready_ack/uncovered x1" in lines
    assert "events: guard-error [pd] ready_ack/error x1" in lines
    assert not any("old" in line for line in lines)
    assert any("agy, codex, grok" in line for line in lines)

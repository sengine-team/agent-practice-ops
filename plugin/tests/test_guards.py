"""Determinism guards: owner questions and ready-work acknowledgments."""

from __future__ import annotations

import json
import subprocess
import time
from argparse import Namespace
from dataclasses import replace
from typing import TYPE_CHECKING

import pytest
from agent_ops import (
    briefs,
    decision_records,
    desk_ready,
    dispatch_worktree_store,
    divisions,
    garden_scan,
    guards,
    handoff_identity,
    handoff_list_view,
    handoffs,
    handoffs_cli,
    handoffs_deliver,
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
    active: bool = True,
    answered: bool = False,
    tabled: bool = False,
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
    row["active"] = active
    if answered:
        row["answer"] = "yes"
    if tabled:
        row["tabled"] = 1.0
        row["tabled_desk"] = "ap"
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
        ({"active": False}, "agent-ops-decision:q-1", "active slot"),
        ({}, None, "no decision IDs"),
        ({}, "agent-ops-decision:q-1 agent-ops-decision:q-2", "2 decision IDs"),
        ({}, "agent-ops-decision:q-9", "no decision record q-9"),
        ({"disposition": "division-review"}, "agent-ops-decision:q-1", "lead"),
        ({"cls": LEAD_CLASS}, "agent-ops-decision:q-1", "lead tier"),
        ({"cls": "no-such-class"}, "agent-ops-decision:q-1", "not in approval"),
        ({"answered": True}, "agent-ops-decision:q-1", "already answered"),
        ({"tabled": True}, "agent-ops-decision:q-1", "tabled"),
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


def test_owner_question_refuses_ambiguous_active_queue() -> None:
    _decision()
    _decision("q-2")
    assert "multiple active" in _ask(STAFF)


def test_owner_question_refuses_stale_choices() -> None:
    _decision()
    [row] = decision_records.list_decisions()
    row["staff_choices"] = []
    divisions.write_json_list(decision_records.path_for_decisions(), [dict(row)])
    assert "stale" in _ask(STAFF)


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
        ({"status": "reverted"}, "h-77"),
        ({"status": "failed"}, "h-77"),
        ({}, "unrelated task h-770"),
        ({"division": "other"}, "h-77"),
    ],
)
def test_dispatch_refusals(tmp_path: Path, kwargs: dict[str, str], task: str) -> None:
    _ = _dispatch(tmp_path, "d-a", task, **kwargs)  # pyright: ignore[reportArgumentType]
    refusal = guards.ready_ack_refusal(_notice(["handoff h-77"]), _ev(("d-a",)))
    assert "no cited active or completed" in refusal


@pytest.mark.parametrize("status", ["done", "merged", "reaped"])
def test_completed_worktree_dispatch_covers_item(tmp_path: Path, status: str) -> None:
    _ = _dispatch(tmp_path, "d-a", "Do handoff h-77 now", status=status)
    assert guards.ready_ack_refusal(_notice(["handoff h-77"]), _ev(("d-a",))) == ""


def test_dispatch_started_before_the_notice_is_accepted(tmp_path: Path) -> None:
    rec = _dispatch(tmp_path, "d-a", "h-77")
    dispatch_worktree_store.upsert_record(
        DispatchWorktree(**{**rec.__dict__, "created_at": 1.0})
    )
    assert guards.ready_ack_refusal(_notice(["handoff h-77"]), _ev(("d-a",))) == ""


def _launch(
    ident: str,
    task: str,
    *,
    mode: str = "garden",
    division: str = DIV,
    **extra: str,
) -> None:
    """A launch record with no worktree record, as a garden or docs worker has."""
    state = dispatch_worktree_store.state_root()
    (state / "dispatches").mkdir(parents=True, exist_ok=True)
    row = {
        "dispatch_id": ident,
        "division": division,
        "mode": mode,
        "task": task,
        "agent": f"agent-{ident}",
        "agent_kind": "claude",
        "machine": "local",
        **extra,
    }
    _ = (state / "dispatches" / f"{ident}.json").write_text(json.dumps(row))


def _live(
    monkeypatch: pytest.MonkeyPatch, live: dict[str, set[str] | None]
) -> list[str]:
    """Fake Herdr agent lists per machine; return the machines asked."""
    asked: list[str] = []

    def fake(machine: str, _herdr: object, _cache: object) -> set[str] | None:
        asked.append(machine)
        return live.get(machine)

    monkeypatch.setattr("agent_ops.dispatch_launch.live_agents", fake)
    return asked


ITEM = "garden fixes for demo-notes"


@pytest.mark.parametrize(
    ("mode", "machine"), [("garden", "local"), ("build", "laptop")]
)
def test_launched_running_dispatch_without_worktree_covers_item(
    monkeypatch: pytest.MonkeyPatch, mode: str, machine: str
) -> None:
    _launch("d-g", "Garden fix for demo-notes", mode=mode, machine=machine)
    asked = _live(monkeypatch, {machine: {"agent-d-g"}})
    assert guards.ready_ack_refusal(_notice([ITEM]), _ev(("d-g",))) == ""
    assert asked == [machine]


@pytest.mark.parametrize(
    "case",
    [
        "dead-pane",
        "other-machine",
        "foreign",
        "failed-kind",
        "unresolved-blocker",
        "unnamed",
        "id-mismatch",
        "no-agent-kind",
        "no-machine",
    ],
)
def test_launched_dispatch_refusals(monkeypatch: pytest.MonkeyPatch, case: str) -> None:
    task = "unrelated" if case == "unnamed" else "fix demo-notes"
    extra = {
        "id-mismatch": {"dispatch_id": "d-other"},
        "no-agent-kind": {"agent_kind": ""},
        "failed-kind": {"agent_kind": "failed"},
        "no-machine": {"machine": ""},
        "other-machine": {"machine": "laptop"},
    }.get(case, {})
    _launch(
        "d-g",
        task,
        mode="garden",
        division="other" if case == "foreign" else DIV,
        **extra,
    )
    names = set[str]() if case == "dead-pane" else {"agent-d-g"}
    _ = _live(monkeypatch, {"local": names, "laptop": set()})
    if case == "unresolved-blocker":
        _ = briefs.add_brief(
            briefs.BriefInput(DIV, "blocked", "still stuck", "blocker", run_id="d-g")
        )
    assert guards.ready_ack_refusal(_notice([ITEM]), _ev(("d-g",)))


@pytest.mark.parametrize("case", ["reported", "reported-docs", "review-mode"])
def test_launched_completed_dispatch_covers_item(
    monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    mode = {"review-mode": "review", "reported-docs": "build"}.get(case, "garden")
    _launch("d-g", "fix demo-notes", mode=mode)
    _ = _live(monkeypatch, {"local": set()})
    if case.startswith("reported"):
        _ = briefs.add_brief(
            briefs.BriefInput(DIV, "done", "fixed it", "info", run_id="d-g")
        )
    assert guards.ready_ack_refusal(_notice([ITEM]), _ev(("d-g",))) == ""


def test_path_like_dispatch_id_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    _launch("d-g", "fix demo-notes")
    _ = _live(monkeypatch, {"local": {"agent-d-g"}})
    assert guards.ready_ack_refusal(_notice([ITEM]), _ev(("../dispatches/d-g",)))


@pytest.mark.parametrize("status", ["reverted", "failed"])
def test_launch_is_ignored_once_its_worktree_record_is_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status: str
) -> None:
    _ = _dispatch(tmp_path, "d-a", "h-77", status=status)
    _launch("d-a", "h-77", mode="build")
    _ = _live(monkeypatch, {"local": {"agent-d-a"}})
    assert guards.ready_ack_refusal(_notice(["handoff h-77"]), _ev(("d-a",)))


def _raise_hosts(*_a: object) -> set[str] | None:
    msg = "bad hosts file"
    raise ValueError(msg)


@pytest.mark.parametrize("failure", ["herdr-down", "hosts", "corrupt-record"])
def test_unreadable_launch_evidence_is_an_error(
    monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    _launch("d-g", "fix demo-notes")
    _ = _live(monkeypatch, {"local": None})
    if failure == "hosts":
        monkeypatch.setattr("agent_ops.dispatch_launch.live_agents", _raise_hosts)
    if failure == "corrupt-record":
        launch = dispatch_worktree_store.state_root() / "dispatches" / "d-g.json"
        _ = launch.write_bytes(b"\xff\xfe not json")
        _ = (launch.parent.parent / "prompts").mkdir(parents=True, exist_ok=True)
        _ = (launch.parent.parent / "prompts" / "dispatch-d-g.md").write_text(
            "fix demo-notes"
        )
    reason = guards.ready_ack_refusal(_notice([ITEM]), _ev(("d-g",)))
    assert "could not be read" in reason
    assert _guard_events() == ["guard-error"]


def test_unrelated_cited_dispatch_does_not_query_herdr(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ = _dispatch(tmp_path, "d-a", "Do handoff h-77 now")
    _launch("d-g", "unrelated work")
    asked = _live(monkeypatch, {"local": None})
    assert (
        guards.ready_ack_refusal(_notice(["handoff h-77"]), _ev(("d-g", "d-a"))) == ""
    )
    assert asked == []


def _hold(key: str, files: str, items: str = "h-88") -> merge_holds.Hold:
    detail = f"files: {files}\nitems: {items}"
    hold = merge_holds.new_hold(key, "same files", "lead", detail=detail)
    return merge_holds.add_hold(hold)


def test_exact_file_hold_covers_item(tmp_path: Path) -> None:
    _ = _dispatch(tmp_path, "d-a", "h-77", edit="a.py")
    hold = _hold("d-a", "a.py")
    reason = guards.ready_ack_refusal(_notice(["handoff h-88"]), _ev(holds=(hold.id,)))
    assert reason == ""


@pytest.mark.parametrize("status", ["returned", "conflict", "failed"])
def test_exact_file_hold_covers_item_for_held_finished_dispatch(
    tmp_path: Path, status: str
) -> None:
    _ = _dispatch(tmp_path, "d-a", "h-77", status=status, edit="a.py")
    hold = _hold("d-a", "a.py")
    reason = guards.ready_ack_refusal(_notice(["handoff h-88"]), _ev(holds=(hold.id,)))
    assert reason == ""


@pytest.mark.parametrize("status", ["merged", "reaped", "reverted"])
def test_exact_file_hold_refuses_terminal_dispatch(tmp_path: Path, status: str) -> None:
    _ = _dispatch(tmp_path, "d-a", "h-77", status=status, edit="a.py")
    hold = _hold("d-a", "a.py")
    reason = guards.ready_ack_refusal(_notice(["handoff h-88"]), _ev(holds=(hold.id,)))
    assert "not an active or held" in reason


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


def test_all_closed_snapshot_is_accepted() -> None:
    h = handoffs.add_handoff(handoffs.HandoffInput(DIV, "done task", "msg"))
    assert handoffs.mark_done(h.id) is not None
    blocker = briefs.add_brief(briefs.BriefInput(DIV, "blocked", "why", "blocker"))
    assert briefs.resolve_brief(blocker.id) is not None
    brief = briefs.add_brief(briefs.BriefInput(DIV, "note", "details", "decision"))
    assert briefs.resolve_brief(brief.id) is not None
    notice = _notice([f"handoff {h.id}", f"blocker {blocker.id}", f"brief {brief.id}"])
    assert guards.ready_ack_refusal(notice, _ev()) == ""


def test_mixed_snapshot_with_one_open_item_is_refused() -> None:
    done_h = handoffs.add_handoff(handoffs.HandoffInput(DIV, "done task", "msg"))
    assert handoffs.mark_done(done_h.id) is not None
    open_h = handoffs.add_handoff(handoffs.HandoffInput(DIV, "open task", "msg"))
    notice = _notice([f"handoff {done_h.id}", f"handoff {open_h.id}"])
    reason = guards.ready_ack_refusal(notice, _ev())
    assert f"handoff {open_h.id}" in reason
    assert f"handoff {done_h.id}" not in reason


def test_unknown_item_is_refused() -> None:
    done_h = handoffs.add_handoff(handoffs.HandoffInput(DIV, "done task", "msg"))
    assert handoffs.mark_done(done_h.id) is not None
    notice = _notice([f"handoff {done_h.id}", "handoff h-missing", "unknown-item"])
    reason = guards.ready_ack_refusal(notice, _ev())
    assert "handoff h-missing" in reason
    assert "unknown-item" in reason
    assert f"handoff {done_h.id}" not in reason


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
    monkeypatch.setattr(handoff_identity, "owns_handoff", lambda _d: True)
    plain = Handoff(division=DIV, title="t", message="hi", id="h-ok", created=1.0)
    acked: list[str] = []

    def ack(item: Handoff, *, now: float | None = None) -> Handoff:
        _ = now
        acked.append(item.id)
        return item

    monkeypatch.setattr(
        handoff_list_view,
        "batch_inbox_items",
        lambda _d, _m, *, new_only: (DIV, [plain, _notice(["handoff h-77"])]),
    )
    monkeypatch.setattr(handoffs_deliver, "acknowledge_receipt", ack)
    args = Namespace(
        handoff_command="ack",
        ids=[],
        new_only=True,
        all_inbox=False,
        division=DIV,
        dispatched=[],
        hold=[],
    )
    code = handoffs_cli.run(args, 10.0)
    captured = capsys.readouterr()
    assert (code, acked) == (1, ["h-ok"])
    assert json.loads(captured.out) == {
        "acknowledged": [plain.to_dict()],
        "count": 1,
    }
    assert "skipped h-n1" in captured.err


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


@pytest.mark.parametrize(
    "title",
    [
        "Parked: unit 4 and reinstall wait on ops queue",
        "parked - waiting on the dispatch queue",
        "Parked: waits on queue",
    ],
)
def test_parked_queue_wording_variants_need_a_separate_worktree(title: str) -> None:
    item = _notice(["handoff h-77"])
    _ = briefs.add_brief(
        briefs.BriefInput(DIV, title, f"d-a\nready-work:{DIV}:abc123def456", "decision")
    )
    assert guards.ready_ack_refusal(item, _ev())


def test_parked_queue_brief_requires_an_active_separate_worktree(
    tmp_path: Path,
) -> None:
    item = _notice(["handoff h-77"])
    _ = briefs.add_brief(
        briefs.BriefInput(
            DIV,
            "Parked: waits on queue",
            "defer worker d-a handoff h-77",
            "decision",
        )
    )
    assert guards.ready_ack_refusal(item, _ev())
    dispatch = _dispatch(tmp_path, "d-a", "h-77")
    dispatch_worktree_store.upsert_record(replace(dispatch, worktree=dispatch.repo))
    assert guards.ready_ack_refusal(item, _ev())
    dispatch_worktree_store.upsert_record(dispatch)
    assert guards.ready_ack_refusal(item, _ev()) == ""
    dispatch_worktree_store.upsert_record(replace(dispatch, status="merged"))
    assert guards.ready_ack_refusal(item, _ev())
    root = dispatch_worktree_store.state_root()
    divisions.write_json_list(
        root / "dispatch-worktrees.json",
        [
            {
                "dispatch_id": "d-a",
                "division": DIV,
                "status": "active",
                "repo": dispatch.repo,
                "worktree": dispatch.worktree,
            }
        ],
    )
    assert guards.ready_ack_refusal(item, _ev())
    divisions.write_json_list(
        root / "offload-returns.json",
        [
            {
                "dispatch_id": "d-a",
                "division": DIV,
                "status": "active",
                "mode": "build",
                "host": "worker",
                "ssh_host": "worker",
                "repo": dispatch.repo,
                "remote_path": "/worktrees/dispatch-d-a",
                "agent": dispatch.agent,
                "base_commit": dispatch.base_commit,
                "created_at": dispatch.created_at,
                "relayed": [],
            }
        ],
    )
    assert guards.ready_ack_refusal(item, _ev()) == ""


def test_historical_check_retains_live_handoff_with_archived_completion() -> None:
    from agent_ops import guards_ready_ack

    item = handoffs.add_handoff(handoffs.HandoffInput(DIV, "live", "message"))
    archive = divisions.state_path() / "archive" / "handoffs"
    archive.mkdir(parents=True)
    (archive / f"{DIV}.jsonl").write_text(json.dumps(replace(item, done=50).to_dict()))
    check = _notice([f"handoff {item.id}"])
    assert guards_ready_ack.reconcile([check], DIV)[check.id]
    assert guards.ready_ack_refusal(check, _ev())


def test_reconcile_only_complete_snapshot(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from agent_ops import cli

    item = handoffs.add_handoff(handoffs.HandoffInput(DIV, "done", "message"))
    assert handoffs.mark_done(item.id)
    closed = f"handoff {item.id}"
    check = _notice([closed])
    mixed = replace(_notice([closed, "handoff open"]), id="mixed")
    malformed = replace(check, id="bad", message=check.message[:-2])
    held = replace(_notice([closed], "000000000000"), id="held")
    _ = merge_holds.add_hold(
        merge_holds.new_hold(f"ready-work:{DIV}:000000000000", "owner", "owner")
    )
    target = divisions.state_path() / "handoffs" / "inbox" / f"{DIV}.json"
    divisions.write_json_list(
        target, [i.to_dict() for i in (check, mixed, malformed, held)]
    )
    original = target.read_bytes()
    args = ["handoff", "reconcile-ready", "--division", DIV]
    assert cli.main(args) == 0
    assert json.loads(capsys.readouterr().out)["eligible"] == [check.id]
    monkeypatch.setattr(handoff_identity, "owns_handoff", lambda _: False)
    assert cli.main([*args, "--apply"]) == 1
    assert target.read_bytes() == original
    monkeypatch.setattr(handoff_identity, "owns_handoff", lambda _: True)
    assert cli.main([*args, "--apply"]) == 0
    assert [
        r["id"] for r in divisions.read_json_list(target) if r.get("delivered")
    ] == [check.id]
    assert cli.main([*args, "--apply"]) == 0


def test_launch_record_plan_units_covers_repo_qualified_plan(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    state = dispatch_worktree_store.state_root()
    (state / "dispatches").mkdir(parents=True, exist_ok=True)
    plan = "docs/plans/2026-12-25-plate-extraction-workflow.md"
    row = {
        "dispatch_id": "d-plan",
        "division": DIV,
        "mode": "build",
        "repo": str(tmp_path / "period-art-reference"),
        "task": "Execute U3",
        "plan_units": [[plan, "U3"]],
        "agent": "agent-d-plan",
        "agent_kind": "claude",
        "machine": "local",
    }
    _ = (state / "dispatches" / "d-plan.json").write_text(json.dumps(row))
    _ = _live(monkeypatch, {"local": {"agent-d-plan"}})
    item = f"plan period-art-reference/{plan}"
    assert guards.ready_ack_refusal(_notice([item]), _ev(("d-plan",))) == ""
    other = f"plan other-repo/{plan}"
    assert "no cited active or completed" in guards.ready_ack_refusal(
        _notice([other]), _ev(("d-plan",))
    )


def test_worktree_repo_matches_repo_relative_plan_in_prompt(tmp_path: Path) -> None:
    plan = "docs/plans/2026-12-25-plate-extraction-workflow.md"
    rec = _dispatch(tmp_path, "d-plan-wt", f"Implement {plan} U3")
    repo_name = rec.repo.rsplit("/", 1)[-1]
    assert (
        guards.ready_ack_refusal(
            _notice([f"plan {repo_name}/{plan}"]), _ev(("d-plan-wt",))
        )
        == ""
    )
    assert "no cited active or completed" in guards.ready_ack_refusal(
        _notice([f"plan other-repo/{plan}"]), _ev(("d-plan-wt",))
    )

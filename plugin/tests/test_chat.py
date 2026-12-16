"""Tests for owner chats keyed by subject in the ``chat`` workspace."""

from __future__ import annotations

import argparse
import json
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from agent_ops import (
    briefs,
    chat,
    chat_cli,
    cli_parallel,
    division_identity,
    divisions,
    garden_host,
    message,
    message_delivery,
    stop_held,
    wake,
)
from agent_ops import interactive as ia
from agent_ops import interactive_labels as labels
from agent_ops import stop_defer as sd
from agent_ops.cli_parallel import perm_spec
from agent_ops.commands import CommandResult

if TYPE_CHECKING:
    from collections.abc import Sequence

    from agent_ops.commands import Runner

Replies = dict[tuple[str, ...], CommandResult]
Calls = list[list[str]]


def _ok(payload: dict[str, object]) -> CommandResult:
    return CommandResult(0, json.dumps({"result": payload}), "")


def _stub(replies: Replies, calls: Calls) -> Runner:
    def run(args: Sequence[str]) -> CommandResult:
        calls.append(list(args))
        hit = (r for p, r in replies.items() if tuple(args[: len(p)]) == p)
        return next(hit, CommandResult(0, "{}", ""))

    return run


def _agents(*rows: tuple[str, str]) -> CommandResult:
    return _ok({"agents": [{"pane_id": p, "agent_status": s} for p, s in rows]})


def _root(pid: str) -> CommandResult:
    return _ok({"root_pane": {"workspace_id": "wC", "pane_id": pid}})


def _has(calls: Calls, *pfx: str) -> list[str] | None:
    return next((c for c in calls if tuple(c[: len(pfx)]) == pfx), None)


def _prompt(calls: Calls) -> str:
    body = (_has(calls, "agent", "prompt") or [""] * 4)[3]
    return Path(body.removeprefix("Read ").removesuffix(" and follow it.")).read_text()


def _sess(slug: str, lbl: str, pid: str) -> ia.InteractiveSession:
    return ia.InteractiveSession(slug, lbl, "ap", "w", pid, "a", "/r", "review", 1, "")


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    cfg, state = tmp_path / "cfg/agent-ops", tmp_path / "st/agent-ops"
    cfg.mkdir(parents=True)
    for k, v in (("XDG_CONFIG_HOME", "cfg"), ("XDG_STATE_HOME", "st")):
        monkeypatch.setenv(k, str(tmp_path / v))
    monkeypatch.setenv("AGENT_OPS_STATE_DIR", str(state))
    toml = '[divisions.agent-practice]\nshort = "ap"\nrepo_prefixes = ["agent-practice-"]\n'
    _ = (cfg / "config.toml").write_text(toml, encoding="utf-8")
    for name in ("agent-practice-demo", "agent-practice-docs", "other-repo"):
        (tmp_path / name / ".git").mkdir(parents=True)
    return state


def _chat(argv: list[str], replies: Replies, calls: Calls) -> int:
    parser = argparse.ArgumentParser()
    chat_cli.register(parser.add_subparsers(dest="command"))
    args = parser.parse_args(["chat", *argv, "--kind", "agy"])
    return chat_cli.cmd_args(args, perm_spec, _stub(replies, calls))


def _desk(*agents: tuple[str, str]) -> Replies:
    ws = [{"workspace_id": "wA", "label": "ap:ovr"}]
    return {
        ("workspace", "list"): _ok({"workspaces": ws}),
        ("workspace", "create"): _root("wC:p1"),
        ("tab", "create"): _root("wC:p2"),
        ("agent", "list"): _agents(*agents),
    }


def test_bound_chat_creates_chat_workspace_not_desk(
    env: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    calls: Calls = []
    repo = str(tmp_path / "agent-practice-demo")
    argv = ["API Design!", "--repo", repo, "--model", "gemini-4-neon-low"]
    assert _chat(argv, _desk(), calls) == 0
    made = _has(calls, "workspace", "create") or []
    assert made[made.index("--label") + 1] == "chat"
    start = _has(calls, "agent", "start") or []
    assert start[start.index("--model") + 1] == "gemini-4-neon-low"
    tab = set(_has(calls, "tab", "create") or [])
    assert {"wC", "chat-int-api-design", "AGENT_OPS_CHAT_SUBJECT=api-design"} <= tab
    assert "AGENT_OPS_DIVISION=agent-practice" in tab
    assert "wA" not in tab
    row = chat.load_subjects(env)[0]
    got = (row.subject, row.title, row.division, row.pane_id)
    assert got == ("api-design", "API Design!", "agent-practice", "wC:p2")
    assert row.handoff_path.endswith("prompts/handoff-chat-api-design.md")
    sess = ia.load_sessions(env)[0]
    assert (sess.tab_label, sess.handoff_path) == (
        "chat-int-api-design",
        row.handoff_path,
    )
    text = _prompt(calls)
    assert "Owner chat session (not a normal worker)" in text
    assert "does not wake a desk" in text
    assert "agent-ops brief add --division agent-practice" in text
    assert 'agent-ops handoff add agent-practice "<title>" "<message>"' in text
    assert "handoff add --division" not in text
    assert "handoff-chat-api-design.md" in text
    assert ["agent", "focus", row.agent] in calls
    assert "opened chat-int-api-design" in capsys.readouterr().out


def test_no_repo_chat_runs_in_shared_folder_unbound(env: Path) -> None:
    calls: Calls = []
    assert _chat(["groceries", "--no-focus"], _desk(), calls) == 0
    tab = _has(calls, "tab", "create") or []
    assert tab[tab.index("--cwd") + 1] == str(chat.chat_folder(env))
    assert "AGENT_OPS_DIVISION=oversee" in tab
    assert 'agent-ops handoff add oversee "<title>" "<message>"' in _prompt(calls)
    assert _has(calls, "agent", "focus") is None
    assert chat.load_subjects(env)[0].division == ""
    known = divisions.load_divisions()
    ap = [env.parent.parent / n for n in ("agent-practice-demo", "agent-practice-docs")]
    assert chat.bind_division(ap, "", known) == "agent-practice"
    assert chat.bind_division([*ap, env.parent.parent / "other-repo"], "", known) == ""
    assert chat.bind_division([], "sys", known) == "sys"


def test_reopen_reuses_live_agent_and_relaunches_exited(env: Path) -> None:
    hp = ia.handoff_path("plans", state_dir=env, kind="chat")
    row = chat.Subject(
        "plans", "Plans", pane_id="wC:p2", agent="ao-p", handoff_path=str(hp)
    )
    chat.save_subject(row, state_dir=env)
    live: Calls = []
    assert _chat(["plans"], _desk(("wC:p2", "working")), live) == 0
    assert _has(live, "tab", "create") is None
    assert ["agent", "focus", "ao-p"] in live
    hp.parent.mkdir(parents=True, exist_ok=True)
    _ = hp.write_text("# Next: compare two options\n", encoding="utf-8")
    listed = chat_cli.list_lines(_stub(_desk(("wC:p2", "idle")), []))
    want = "plans\tPlans\trepos=-\tdivision=-\tagent=ao-p\tpane=wC:p2\tlive"
    assert listed == [want + "\thandoff pending"]
    dead: Calls = []
    assert _chat(["plans"], _desk(("wC:p2", "exited")), dead) == 0
    assert _has(dead, "tab", "create") is not None
    assert not hp.exists()
    archived = list((hp.parent / "archive").glob("handoff-chat-plans-*.md"))
    assert len(archived) == 1
    assert f"First read {archived[0]}" in _prompt(dead)


def test_refusals_launch_nothing(env: Path, tmp_path: Path) -> None:
    calls: Calls = []
    rep = {**_desk(), ("agent", "list"): CommandResult(1, "", "no server")}
    assert _chat(["plans"], rep, calls) == _chat([], _desk(), calls) == 1
    assert _chat(["--from-brief", "b-missing"], _desk(), calls) == 1
    run = _stub(_desk(), calls)
    bad = chat_cli.options_from_args(argparse.Namespace(mode="garden"), perm_spec)
    assert chat.open_chat(
        chat.Subject("x", "x"), bad, run, state_dir=env
    ).error.startswith("chat mode")
    opts = chat_cli.options_from_args(argparse.Namespace(mode="build"), perm_spec)
    for repos in ((), (str(tmp_path / "a"), str(tmp_path / "b"))):
        got = chat.open_chat(chat.Subject("x", "x", repos), opts, run, state_dir=env)
        assert "one --repo" in got.error
    assert _has(calls, "tab", "create") is _has(calls, "workspace", "create") is None


def test_same_slug_on_desk_and_chat_keeps_both(tmp_path: Path) -> None:
    ia.record_session(_sess("docs", "ap:ovr-int-docs", "w:p1"), state_dir=tmp_path)
    ia.record_session(_sess("docs", "chat-int-docs", "w:p2"), state_dir=tmp_path)
    got = [s.tab_label for s in ia.load_sessions(tmp_path)]
    assert got == ["ap:ovr-int-docs", "chat-int-docs"]


def test_labels_agree_and_garden_sees_chat_handoffs(tmp_path: Path) -> None:
    names = ("chat-int-x", "int:x", "oversee-int-x", "ap:ovr-int-x", "ovr:ap-int-x")
    for lbl in (*names, "chat", "ap:ao"):
        same = division_identity.is_interactive_label(lbl)
        assert labels.is_interactive_label(lbl) == same
    assert labels.is_interactive_label("chat-int-x")
    assert division_identity.interactive_slug_from_label("chat-int-plans") == "plans"
    hp = ia.handoff_path("plans", state_dir=tmp_path, kind="chat")
    hp.parent.mkdir(parents=True)
    _ = hp.write_text("# Pick a store\n", encoding="utf-8")
    want = f"interactive: unfinished handoff chat-plans ({hp}) — Pick a store"
    assert ia.scan_unfinished_handoffs(tmp_path) == [want]


def test_sweep_closes_exited_chat_tab_and_keeps_live(tmp_path: Path) -> None:
    for slug, pid in (("gone", "wC:p2"), ("live", "wC:p3")):
        ia.record_session(_sess(slug, f"chat-int-{slug}", pid), state_dir=tmp_path)
    panes = [
        {"pane_id": "wC:p2", "label": "chat-int-gone", "agent_status": "exited"},
        {"pane_id": "wC:p3", "label": "chat-int-live", "agent_status": "idle"},
    ]
    rep = {("pane", "list"): _ok({"panes": panes}), ("agent", "list"): _agents()}
    res = ia.sweep_interactive_tabs(_stub(rep, []), state_dir=tmp_path)
    assert res.closed_panes == ("wC:p2",)
    assert [s.slug for s in ia.load_sessions(tmp_path)] == ["live"]


def test_chat_end_of_turn_files_no_notice(env: Path, tmp_path: Path) -> None:
    del env
    base = {"AGENT_OPS_DISPATCH_ID": "d-c", "AGENT_OPS_DIVISION": "ap"}
    base |= {"AGENT_OPS_REPO": "r", "HERDR_PANE_ID": "w:p1"}
    path = tmp_path / "t.jsonl"
    row = {"type": "user", "toolUseResult": {"backgroundTaskId": "b1", "stdout": ""}}
    _ = path.write_text(json.dumps(row) + "\n", encoding="utf-8")

    def herdr(_args: Sequence[str]) -> CommandResult:
        return CommandResult(0, "  1 shell still running\n")

    for transcript in ("", str(path)):
        payload = {"transcript_path": transcript}
        chat_env = {**base, chat.ENV_SUBJECT: "plans"}
        assert sd.on_stop(payload, chat_env, 1.0, herdr) is None
    assert stop_held.load(stop_held.hold_path()) == []
    assert briefs.list_briefs("ap") == []
    assert sd.on_stop({"transcript_path": str(path)}, base, 1.0, herdr) is None
    assert [h.dispatch_id for h in stop_held.load(stop_held.hold_path())] == ["d-c"]


def test_from_brief_and_build_mode(env: Path, tmp_path: Path) -> None:
    bi = briefs.BriefInput("agent-practice", "Audit Followup", "Check timer units.")
    item = briefs.add_brief(bi, state_dir=env)
    calls: Calls = []
    assert _chat(["--from-brief", item.id, "--no-focus"], _desk(), calls) == 0
    r = chat.load_subjects(env)[0]
    want = ("audit-followup", "Audit Followup", "agent-practice")
    assert (r.subject, r.title, r.division) == want
    assert "Check timer units." in _prompt(calls)
    assert _chat(["custom", "--from-brief", item.id, "--no-focus"], _desk(), []) == 0
    assert {s.subject for s in chat.load_subjects(env)} == {"audit-followup", "custom"}
    repo = tmp_path / "agent-practice-build"
    repo.mkdir()
    init = "git init -b master"
    commit = "git -c user.name=T -c user.email=t@x commit --allow-empty -m i"
    for line in (init, commit):
        subprocess.run(line.split(), cwd=repo, check=True, capture_output=True)
    bcalls: Calls = []
    argv = ["fix-bug", "--repo", str(repo), "--mode", "build", "--no-focus"]
    assert _chat([*argv, "--scope", "existing-module-fix"], _desk(), bcalls) == 0
    tab = _has(bcalls, "tab", "create") or []
    assert "chat-int-fix-bug" in tab
    assert tab[tab.index("--cwd") + 1] != str(repo)


def test_owner_chat_isolated_from_oversee_desks_and_ticks(env: Path) -> None:
    assert _chat(["side-topic", "--no-focus"], _desk(), []) == 0
    agent = chat.load_subjects(env)[0].agent
    rows = [
        {"name": n, "pane_id": p, "agent_status": "idle", "interactive_ready": True}
        for n, p in ((agent, "wC:p2"), ("ovr-ap", "wA:p1"), ("oversee", "wO:p1"))
    ]
    w = wake.WakeOptions(pointer=True)
    res = wake.wake_agent("oversee", "ping", opts=w)
    assert (res.outcome, wake.pointer_mark("oversee").exists()) == ("queued", False)
    gcalls: list[list[str]] = []
    assert garden_host.notify_oversee(
        "digest", lambda a, _: (gcalls.append(list(a)), CommandResult(0, ""))[1]
    )
    assert gcalls == []
    _ = wake.pointer_mark("oversee").write_text("oversee", encoding="utf-8")
    dw = wake.wake_agent("ovr-ap", "w", division="agent-practice", opts=w)
    assert dw.outcome == "queued"
    rd = CommandResult(0, "> \n")
    r_chat = {("agent", "list"): _ok({"agents": rows[:1]}), ("agent", "read"): rd}
    r_all = {("agent", "list"): _ok({"agents": rows}), ("agent", "read"): rd}
    fl = message_delivery.flush_pointers
    c1: Calls = []
    assert not message.is_oversee_target(agent, _stub(r_chat, c1), [])
    assert not any(r.typed for r in fl(herdr=_stub(r_chat, c1)))
    assert _has(c1, "agent", "prompt") is None
    c2: Calls = []
    typed = fl(herdr=_stub(r_all, c2))
    assert {r.agent for r in typed if r.typed} == {"oversee", "ovr-ap"}
    assert all(c[2] != agent for c in c2 if c[:2] == ["agent", "prompt"])
    known = divisions.load_divisions()
    assert not any(divisions.find_desk(k, known) for k in (agent, "chat", "chat-int-x"))
    assert cli_parallel.cmd_tick("", False, False, {}, 1e9) == 0
    assert cli_parallel.cmd_tick_dispatches() == 0
    assert [s.subject for s in chat.load_subjects(env)] == ["side-topic"]

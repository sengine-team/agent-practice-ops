"""Tests for the singleton oversee Herdr workspace manager."""

from __future__ import annotations

import json
import socket
import tempfile
import threading
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from agent_ops import decision_scan, divisions, oversee
from agent_ops.commands import CommandResult, Runner

if TYPE_CHECKING:
    from collections.abc import Sequence


def _fake_runner(
    responses: dict[tuple[str, ...], str],
    calls: list[list[str]],
) -> Runner:
    def run(args: Sequence[str]) -> CommandResult:
        cmd = list(args)
        calls.append(cmd)
        for prefix, out in responses.items():
            if tuple(cmd[: len(prefix)]) == prefix:
                return CommandResult(0, out, "")
        return CommandResult(0, "{}", "")

    return run


def _res(**payload: object) -> str:
    return json.dumps({"result": payload})


def test_oversee_queued_question_is_not_a_dialog() -> None:
    pane = "wOV:p1"
    footer = (
        "• Queued follow-up inputs\n  ? 1 question\n    shift+← to answer\n\n"
        "\u203a Ask Codex to do anything\n\n  GPT-6.2-Sol medium · /work · Audit\n"
        "  ← for agents · ? for shortcuts\n"
    )
    responses = {
        ("workspace", "list"): _res(
            workspaces=[{"workspace_id": "wOV", "label": "oversee"}]
        ),
        ("agent", "list"): _res(
            agents=[
                {
                    "pane_id": pane,
                    "workspace_id": "wOV",
                    "name": "oversee",
                    "agent": "codex",
                    "agent_status": "blocked",
                }
            ]
        ),
    }
    run = _fake_runner(responses, [])
    for count in range(1, 4):
        responses["pane", "read", pane] = (
            f"    ▸ Ran {count} audit commands\n\n{footer}"
        )
        snapshot = decision_scan.collect(run, {}, now=120 * count)
        assert snapshot is not None
        assert snapshot.observed == {pane}
        assert snapshot.dialogs == ()

    for screen, kind in (
        (f"{footer}\nA separate transport check needs input.", "unknown"),
        ("Use a different transport slot?\nEnter to select", "question"),
    ):
        responses["pane", "read", pane] = screen
        snapshot = decision_scan.collect(run, {}, now=480)
        assert snapshot is not None
        assert [dialog.kind for dialog in snapshot.dialogs] == [kind]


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
    want = {"--model", "gemini-4-hydrogen-high", "--dangerously-skip-permissions"}
    assert want <= set(sc)
    perms = json.loads(sc[sc.index("--settings") + 1])["permissions"]
    deny = ("gh release *", "git push --force *", "rm -rf ~ *")
    assert (
        "allow" not in perms,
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
    rep = {
        ("workspace", "list"): _res(
            workspaces=[{"workspace_id": "wOV", "label": "oversee"}]
        )
    }
    res, _, moved = _run_ensure(oversee.OverseeOptions(top_only=True), rep)
    assert (res, moved) == (oversee.OverseeResult("top", "wOV", None, False), [])
    with pytest.raises(oversee.OverseeError, match="No oversee workspace"):
        _ = _run_ensure(
            oversee.OverseeOptions(top_only=True),
            {("workspace", "list"): _res(workspaces=[])},
            env={},
        )


def test_move_workspace_to_top_sends_socket_move_request() -> None:
    received: list[dict[str, object]] = []
    ready = threading.Event()
    with tempfile.TemporaryDirectory(prefix="ao-") as sock_dir:
        sock_path = Path(sock_dir) / "h.sock"

        def serve() -> None:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as srv:
                srv.bind(str(sock_path))
                srv.listen(1)
                ready.set()
                conn, _ = srv.accept()
                with conn:
                    received.append(
                        json.loads(conn.makefile("r", encoding="utf-8").readline())
                    )
                    conn.sendall(b'{"id":"oversee-top","result":{"ok":true}}\n')

        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        assert ready.wait(timeout=2.0)
        oversee.move_workspace_to_top("wOV", str(sock_path))
        thread.join(timeout=2.0)
    want = {
        "id": "oversee-top",
        "method": "workspace.move",
        "params": {"workspace_id": "wOV", "insert_index": 0},
    }
    assert received == [want]


def test_dispatch_worker_spawns_into_agent_ops_workspace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agent_ops import dispatch_worker

    cfg_dir = tmp_path / "config/agent-ops"
    cfg_dir.mkdir(parents=True)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    repo = tmp_path / "agent-practice-demo"
    (repo / ".git").mkdir(parents=True)
    toml = '[divisions.agent-practice]\nshort = "ap"\nrepo_prefixes = ["agent-practice-"]\n'
    _ = (cfg_dir / "config.toml").write_text(toml, encoding="utf-8")
    calls: list[list[str]] = []
    rp1 = {"workspace_id": "wD1", "pane_id": "wD1:p1"}
    runner = _fake_runner(
        {
            ("workspace", "list"): _res(workspaces=[]),
            ("workspace", "create"): _res(root_pane=rp1),
        },
        calls,
    )
    opts = dispatch_worker.DispatchOptions(
        str(repo), "Fix flaky test", "investigate", "agy", "flaky"
    )
    res = dispatch_worker.dispatch_worker(opts, runner=runner)
    assert (res.error, res.workspace, res.pane) == ("", "wD1", "wD1:p1")
    assert "ap:ao" in next(c for c in calls if c[:2] == ["workspace", "create"])
    p = next(c for c in calls if c[:2] == ["agent", "prompt"])[3]
    assert (p.startswith("Read "), p.endswith(" and follow it.")) == (True, True)
    body = Path(p[5:-15]).read_text("utf-8")
    assert all(tok in body for tok in ("agent-ops brief add", "Read-only"))
    assert "wait-for-cpu" not in body

    fail_calls: list[list[str]] = []
    rp2 = {"workspace_id": "wD2", "pane_id": "wD2:p1"}
    fail_map = {
        ("workspace", "list"): CommandResult(0, _res(workspaces=[]), ""),
        ("workspace", "create"): CommandResult(0, _res(root_pane=rp2), ""),
        ("agent", "start"): CommandResult(1, "", "start boom"),
    }

    def fail_start(args: Sequence[str]) -> CommandResult:
        fail_calls.append(list(args))
        return fail_map.get(tuple(args[:2]), CommandResult(0, "{}", ""))

    d_bad = dispatch_worker.DispatchOptions(
        str(repo), "Fix", "investigate", "agy", "bad"
    )
    bad = dispatch_worker.dispatch_worker(d_bad, runner=fail_start)
    assert ("start boom" in bad.error, ["pane", "close", "wD2:p1"] in fail_calls) == (
        True,
        True,
    )


def test_oversee_and_division_briefs_require_question_tool() -> None:
    from agent_ops import divisions, oversee_target

    div = divisions.Division(name="agent-practice", short="ap")
    gen = oversee_target.general_target().brief
    div_b = oversee_target.division_brief(div, {"agent-practice": div})
    for brief in (gen, div_b):
        assert "division expert" in brief
        assert "old and new terms" in brief
        assert "owner-only decision" in brief
        assert "pending" in brief
        assert "independent" in brief
        assert "acknowledges" in brief
    assert all("ask_question" in b and "AskUserQuestion" in b for b in (gen, div_b))
    for tok in ("IMMEDIATELY on turn 1", "NEVER fall back to native host", "empty"):
        assert tok in div_b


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


def test_build_worker_prompts_include_wait_for_cpu(tmp_path: Path) -> None:
    from agent_ops import dispatch_worktree, interactive

    wt = dispatch_worktree.DispatchWorktree("d", "ap", "/r", "/w", "b", "a", "g", 0.0)
    assert all("wait-for-cpu" in dispatch_worktree.build_note(x) for x in (None, wt))
    spec, fn = interactive.InteractiveSpec, interactive.interactive_brief
    assert "wait-for-cpu" in fn(spec(tmp_path, "ap", "ap", "build", "d", "x"), "Fix")
    assert "wait-for-cpu" not in fn(spec(tmp_path, "ap", "ap", "review", "d", "x"), "R")


def test_layout_orders_oversee_tree_home_interactive_and_workers() -> None:
    from agent_ops import divisions, layout

    configured = divisions.parse_divisions(
        {
            "books": {"short": "books"},
            "public-domain": {"short": "pd", "parent": "books"},
            "pdomain": {"short": "pda", "parent": "public-domain"},
            "standard-ebooks": {"short": "seb", "parent": "public-domain"},
            "series-engine": {"short": "se", "parent": "books"},
            "agent-practice": {"short": "ap"},
        }
    )
    raw = (
        "w1/ap:ao/idle w2/immich-config/idle w3/seb:ovr/idle w4/oversee/idle "
        "w5/agent-runs:se-llm/working w6/books:ovr/idle w7/~/unknown w8/ovr:pd/idle "
        "w9/ap:ovr/idle w10/pda:ovr/idle w11/books:ao/idle w12/pd:ao/working "
        "w13/ao/idle w14/misc:ao/done w15/oversee:ao/unknown w16/workbench/idle"
    )
    rows = [layout.WorkspaceRow(*tok.split("/")) for tok in raw.split()]
    ordered = layout.compute_order(rows, configured)
    expected = (
        "oversee oversee:ao books:ovr books:ao ovr:pd pd:ao pda:ovr seb:ovr ap:ovr ap:ao "
        "~ immich-config workbench agent-runs:se-llm ao misc:ao"
    )
    assert " ".join(r.label for r in ordered) == expected


@pytest.mark.parametrize("leader_label", ["seb:ovr", "std-ebooks:ovr"])
@pytest.mark.parametrize("worker_label", ["seb:ao", "std-ebooks:ao"])
def test_workspace_prefix_keeps_routing_through_partial_rename(
    leader_label: str, worker_label: str
) -> None:
    from agent_ops import layout
    from agent_ops.oversee_target import division_target
    from agent_ops.rotate_policy import find_leader

    configured = divisions.parse_divisions(
        {
            "standard-ebooks": {"short": "seb", "workspace_prefix": "std-ebooks"},
            "books": {"short": "books"},
        }
    )
    div = configured["standard-ebooks"]
    target = division_target(div, configured)
    assert divisions.find_division("std-ebooks", configured) == div
    assert divisions.find_division("seb", configured) == div
    assert target.workspace_label == "std-ebooks:ovr"
    assert target.session_label == "seb:ovr"
    assert target.agent_name == "ovr-seb"
    assert divisions.worker_workspace_labels(div) == ("std-ebooks:ao", "seb:ao")
    leader = find_leader(
        configured, [], {leader_label: ("leader", "idle")}, "seb", target.session_label
    )
    assert leader is not None
    assert leader.ws_id == "leader"
    rows = [
        layout.WorkspaceRow("books", "books:ovr"),
        layout.WorkspaceRow("workers", worker_label),
        layout.WorkspaceRow("leader", leader_label),
    ]
    assert [row.workspace_id for row in layout.compute_order(rows, configured)] == [
        "leader",
        "workers",
        "books",
    ]


def test_oversee_division_does_not_pin_top(tmp_path: Path) -> None:
    divs = divisions.parse_divisions({"pdomain": {"short": "pd", "cwd": str(tmp_path)}})
    calls: list[list[str]] = []
    moved: list[str] = []
    ws_rows: list[dict[str, str]] = []

    def fake_herdr(args: Sequence[str]) -> CommandResult:
        calls.append(list(args))
        head = tuple(args[:2])
        if head == ("workspace", "list"):
            return CommandResult(0, json.dumps({"result": {"workspaces": ws_rows}}), "")
        if head == ("agent", "list"):
            return CommandResult(0, json.dumps({"result": {"agents": []}}), "")
        if head in (("workspace", "create"), ("tab", "create")):
            root = {"workspace_id": "wPD", "pane_id": "wPD:p1"}
            return CommandResult(0, json.dumps({"result": {"root_pane": root}}), "")
        return CommandResult(0, json.dumps({"result": {}}), "")

    res = oversee.ensure_oversee(
        oversee.OverseeOptions(division="pd", kind="agy"),
        runner=fake_herdr,
        move_fn=lambda ws, _sock: moved.append(ws),
        configured=divs,
    )
    assert (res.label, res.moved_to_top, moved) == ("pd:ovr", False, [])
    ws_create = next(c for c in calls if c[:2] == ["workspace", "create"])
    assert {"--label", "pd:ovr", "AGENT_RUNS_DIVISION=pdomain"} <= set(ws_create)

    ws_rows.append({"workspace_id": "wLEG", "label": "ovr:pd"})
    migrated = oversee.ensure_oversee(
        oversee.OverseeOptions(division="pd", kind="agy"),
        runner=fake_herdr,
        configured=divs,
    )
    assert (migrated.action, migrated.workspace_id) == ("restarted", "wLEG")
    assert ["workspace", "rename", "wLEG", "pd:ovr"] in calls


def test_scheduled_oversee_uses_temporary_override(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from agent_ops import quota_select

    def override(args: Sequence[str]) -> CommandResult:
        assert list(args) == ["override", "show", "--json", "--no-refresh"]
        return CommandResult(
            0, '{"active":true,"agent":"codex","model":"gpt-6.2-sol"}', ""
        )

    monkeypatch.setattr(quota_select, "make_runner", lambda *_a, **_k: override)
    responses = {
        ("workspace", "list"): _res(workspaces=[]),
        ("agent", "list"): _res(agents=[]),
        ("workspace", "create"): _res(
            root_pane={"workspace_id": "wOV", "pane_id": "wOV:p1"}
        ),
    }
    _, calls, _ = _run_ensure(oversee.OverseeOptions(), responses)
    start = next(call for call in calls if call[:2] == ["agent", "start"])
    assert start[3:5] == ["--kind", "codex"]
    assert start[start.index("-m") + 1] == "gpt-6.2-sol"


def test_override_lookup_failure_stops_start_before_opening_a_pane(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from agent_ops import quota_select

    monkeypatch.setattr(
        quota_select,
        "make_runner",
        lambda *_a, **_k: (
            lambda _args: CommandResult(1, "", "override state unreadable")
        ),
    )
    calls: list[list[str]] = []
    with pytest.raises(quota_select.OverrideError, match="override state unreadable"):
        _ = oversee.ensure_oversee(runner=_fake_runner({}, calls))
    assert calls == [["workspace", "list"], ["agent", "list"]]


def test_dispatch_temporary_override_reports_native_launch_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from agent_ops import dispatch_worker, quota_select

    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    monkeypatch.setattr(
        quota_select, "active_override", lambda _role: ("codex", ("-m", "gpt-6.2-sol"))
    )
    calls: list[list[str]] = []
    fake = _fake_runner(
        {
            ("workspace", "create"): _res(
                root_pane={"workspace_id": "wQ1", "pane_id": "wQ1:p1"}
            )
        },
        calls,
    )

    def herdr(args: Sequence[str]) -> CommandResult:
        reply = fake(args)
        if list(args[:2]) == ["agent", "start"]:
            return CommandResult(1, "", "Codex account quota unavailable")
        return reply

    options = dispatch_worker.DispatchOptions(str(repo), "Inspect files", "investigate")
    result = dispatch_worker.dispatch_worker(options, runner=herdr)
    assert "Codex account quota unavailable" in result.error
    (start,) = [call for call in calls if call[:2] == ["agent", "start"]]
    assert start[3:5] == ["--kind", "codex"]
    assert start[start.index("-m") + 1] == "gpt-6.2-sol"
    assert ["pane", "close", "wQ1:p1"] in calls


def test_dispatch_strength_keeps_kind_and_model_pins() -> None:
    from agent_ops import cli, cli_parallel, dispatch_worker, quota_select

    with pytest.raises(SystemExit):
        _ = cli._parser().parse_args(["dispatch", "repo", "t", "--strength", "ultra"])
    argv = ["dispatch", "repo", "t", "--kind", "grok", "--model", "kept"]
    argv += ["--strength", "max", "--effort", "high"]
    opts = dispatch_worker.options_from_args(
        cli._parser().parse_args(argv), cli_parallel.perm_spec
    )
    assert (opts.kind, opts.model, opts.strength, opts.effort) == (
        "grok",
        "kept",
        "max",
        "high",
    )

    def run(argv: Sequence[str]) -> CommandResult:
        assert argv[-4:] == ["--strength", "max", "--effort", "high"]
        body = '{"kind": "claude", "model": "from-pick", "effort": "low"}'
        return CommandResult(0, body, "")

    host, flags, fallback = dispatch_worker._worker_host(
        opts,
        quota_select.SelectContext(
            "build", strength="max", effort="high", quota_runner=run
        ),
    )
    assert host == "claude"
    assert fallback is False
    assert "kept" in flags
    assert "from-pick" not in flags

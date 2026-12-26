"""Tests for dispatch, decision-scan, and worker prompt helpers split from test_oversee."""

from __future__ import annotations

import json
import socket
import tempfile
import threading
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from agent_ops import decision_scan, dispatch_worker, divisions, oversee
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
        if tuple(cmd[:2]) == ("agent", "read"):
            return CommandResult(0, "───\n> \n───\n", "")
        if tuple(cmd[:2]) == ("agent", "get"):
            return CommandResult(0, _res(agent={"agent_status": "working"}), "")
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

    for screen, kinds in (
        (f"{footer}\nA separate transport check needs input.", ["unknown"]),
        ("Use a different transport slot?\nEnter to select", []),
    ):
        responses["pane", "read", pane] = screen
        snapshot = decision_scan.collect(run, {}, now=480)
        assert snapshot is not None
        assert [dialog.kind for dialog in snapshot.dialogs] == kinds


def test_dispatch_worker_spawns_into_agent_ops_workspace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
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


def test_build_worker_prompts_include_wait_for_cpu(tmp_path: Path) -> None:
    from agent_ops import dispatch_worktree, interactive

    wt = dispatch_worktree.DispatchWorktree("d", "ap", "/r", "/w", "b", "a", "g", 0.0)
    assert all("wait-for-cpu" in dispatch_worktree.build_note(x) for x in (None, wt))
    spec, fn = interactive.InteractiveSpec, interactive.interactive_brief
    assert "wait-for-cpu" in fn(spec(tmp_path, "ap", "ap", "build", "d", "x"), "Fix")
    assert "wait-for-cpu" not in fn(spec(tmp_path, "ap", "ap", "review", "d", "x"), "R")


def test_dispatch_temporary_override_reports_native_launch_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from agent_ops import quota_select

    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    pinned = ("codex", ("-m", "gpt-6.2-sol"))
    monkeypatch.setattr(quota_select, "active_override", lambda _role, **_kw: pinned)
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


@pytest.mark.parametrize("tier", ["light", "fast"])
def test_dispatch_strength_keeps_kind_and_model_pins(tier: str) -> None:
    from agent_ops import cli, cli_parallel, quota_select

    with pytest.raises(SystemExit):
        _ = cli._parser().parse_args(["dispatch", "repo", "t", "--strength", "ultra"])
    argv = ["dispatch", "repo", "t", "--kind", "grok", "--model", "kept"]
    argv += ["--strength", tier, "--effort", "high"]
    opts = dispatch_worker.options_from_args(
        cli._parser().parse_args(argv), cli_parallel.perm_spec
    )
    assert (opts.kind, opts.model, opts.strength, opts.effort) == (
        "grok",
        "kept",
        "fast",
        "high",
    )

    def run(argv: Sequence[str]) -> CommandResult:
        assert argv[-4:] == ["--strength", "fast", "--effort", "high"]
        body = '{"kind": "claude", "model": "from-pick", "effort": "low"}'
        return CommandResult(0, body, "")

    host, flags, fallback = dispatch_worker.worker_host(
        opts,
        quota_select.SelectContext(
            "build", strength=opts.strength, effort=opts.effort, quota_runner=run
        ),
    )
    assert host == "claude"
    assert fallback is False
    assert "kept" in flags
    assert "from-pick" not in flags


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


def test_oversee_and_division_briefs_require_question_tool() -> None:
    from agent_ops import oversee_target

    div = divisions.Division(name="agent-practice", short="ap")
    gen = oversee_target.general_target().brief
    div_b = oversee_target.division_brief(div, {"agent-practice": div})
    for brief in (gen, div_b):
        assert "division expert" in brief
        assert "old and new terms" in brief
        assert "agent-ops decisions route-question ID REVISION" in brief
        assert "owner-only decision" in brief
        assert "pending" in brief
        assert "independent" in brief
        assert "acknowledges" in brief
    assert all("ask_question" in b and "AskUserQuestion" in b for b in (gen, div_b))
    for tok in ("IMMEDIATELY on turn 1", "NEVER fall back to native host", "empty"):
        assert tok in div_b


def test_layout_orders_oversee_interactive_tree_and_workers() -> None:
    from agent_ops import layout

    configured = divisions.parse_divisions(
        {
            "books": {"short": "books"},
            "public-domain": {"short": "pd", "parent": "books"},
            "scans": {"short": "pda", "parent": "public-domain"},
            "ebooks": {"short": "seb", "parent": "public-domain"},
            "data-engine": {"short": "se", "parent": "books"},
            "agent-practice": {"short": "ap"},
        }
    )
    raw = (
        "w1/ap:ao/idle w2/photos-config/idle w3/seb:ovr/idle w4/oversee/idle "
        "w5/agent-runs:se-llm/working w6/books:ovr/idle w7/~/unknown w8/ovr:pd/idle "
        "w9/ap:ovr/idle w10/pda:ovr/idle w11/books:ao/idle w12/pd:ao/working "
        "w13/ao/idle w14/misc:ao/done w15/oversee:ao/unknown w16/workbench/idle"
    )
    rows = [layout.WorkspaceRow(*tok.split("/")) for tok in raw.split()]
    ordered = layout.compute_order(rows, configured)
    expected = (
        "oversee oversee:ao photos-config ~ workbench books:ovr books:ao ovr:pd pd:ao "
        "pda:ovr seb:ovr ap:ovr ap:ao agent-runs:se-llm ao misc:ao"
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
            "ebooks": {"short": "seb", "workspace_prefix": "std-ebooks"},
            "books": {"short": "books"},
        }
    )
    div = configured["ebooks"]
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


def _start_oversee(
    opts: oversee.OverseeOptions,
) -> tuple[oversee.OverseeResult, list[list[str]]]:
    calls: list[list[str]] = []
    responses = {
        ("workspace", "list"): _res(workspaces=[]),
        ("agent", "list"): _res(agents=[]),
        ("workspace", "create"): _res(
            root_pane={"workspace_id": "wOV", "pane_id": "wOV:p1"}
        ),
    }
    result = oversee.ensure_oversee(
        opts,
        environ={"HERDR_SOCKET_PATH": "/tmp/herdr.sock"},
        runner=_fake_runner(responses, calls),
        move_fn=lambda _ws, _sock: None,
    )
    return result, calls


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
    _, calls = _start_oversee(oversee.OverseeOptions())
    start = next(call for call in calls if call[:2] == ["agent", "start"])
    assert start[3:5] == ["--kind", "codex"]
    assert start[start.index("-m") + 1] == "gpt-6.2-sol"


def test_fresh_explicit_codex_oversee_falls_back_on_untrusted_hooks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agent_ops import codex_fallback, quota_select
    from agent_ops.codex_hook_gate import HookCheck

    monkeypatch.setattr(
        codex_fallback,
        "check_pane",
        lambda *_: (HookCheck(untrusted=("stop",)), tmp_path),
    )
    monkeypatch.setattr(quota_select, "pick_desk_fallback", lambda _: None)
    result, calls = _start_oversee(
        oversee.OverseeOptions(kind="codex", cwd=str(tmp_path))
    )
    assert "started claude instead" in result.fallback
    starts = [call[3:5] for call in calls if call[:2] == ["agent", "start"]]
    assert starts == [["--kind", "claude"]]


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


def test_operator_scoping_and_default_cwd_excludes_grok(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agent_ops import projects_root, prompt_snapshot

    work, repo = tmp_path / "projects", tmp_path / "projects" / "demo"
    chome, xhome = tmp_path / "claude", tmp_path / "codex"
    for d in (repo, chome, xhome):
        d.mkdir(parents=True)
    monkeypatch.setenv(projects_root.PROJECTS_ROOT_ENV, str(work))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(chome))
    monkeypatch.setenv("CODEX_HOME", str(xhome))
    cats = {"agent-ops@l": True, "agent-knowledge@l": True, "writing-python@l": True}
    _ = (chome / "settings.json").write_text(json.dumps({"enabledPlugins": cats}))
    _ = (xhome / "config.toml").write_text(
        '[plugins."agent-ops@l"]\nenabled = true\n[plugins."outlook@l"]\nenabled = true\n'
    )
    divs = divisions.parse_divisions({"ap": {"short": "ap", "repos": [str(repo)]}})
    assert prompt_snapshot.default_cwd(None, divs["ap"]) == str(work)
    rp = {"workspace_id": "w1", "pane_id": "w1:p1"}
    rep = {
        ("workspace", "list"): _res(workspaces=[]),
        ("agent", "list"): _res(agents=[]),
        ("workspace", "create"): _res(root_pane=rp),
    }

    def start(kind: str, division: str | None = None) -> tuple[list[str], list[str]]:
        calls: list[list[str]] = []
        opts = oversee.OverseeOptions(division=division, kind=kind)
        _ = oversee.ensure_oversee(
            opts,
            environ={"HERDR_SOCKET_PATH": "/tmp/h"},
            runner=_fake_runner(rep, calls),
            move_fn=lambda _w, _s: None,
            configured=divs,
        )
        return (
            next(c for c in calls if c[:2] == ["workspace", "create"]),
            next(c for c in calls if c[:2] == ["agent", "start"]),
        )

    ws_ap, c_cmd = start("claude", "ap")
    assert ws_ap[ws_ap.index("--cwd") + 1] == str(work)
    got_c = json.loads(Path(c_cmd[c_cmd.index("--settings") + 1]).read_text())
    assert got_c["enabledPlugins"] == {**cats, "writing-python@l": False}
    _, x_cmd = start("codex")
    assert "plugins.outlook@l.enabled=false" in x_cmd
    assert "plugins.agent-ops@l.enabled=false" not in x_cmd
    with pytest.raises(oversee.OverseeError, match="standing desk pool excludes Grok"):
        start("grok", "ap")


def test_dispatch_refuses_model_that_belongs_to_another_host(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agent_ops import quota_desks, quota_select

    assert quota_desks.model_mismatch("claude", ("--model", "gpt-6.1-terra"))
    assert quota_desks.model_mismatch("codex", ("-m", "claude-opus-5-5"))
    assert quota_desks.model_mismatch("agy", ("--model", "gpt-6.2-sol"))
    assert not quota_desks.model_mismatch("claude", ("--model", "claude-opus-5-5"))
    assert not quota_desks.model_mismatch("claude", ("--model", "opus"))
    assert not quota_desks.model_mismatch("codex", ("-m", "gpt-6.2-sol"))
    assert not quota_desks.model_mismatch("agy", ("--model", "custom-local"))
    assert not quota_desks.model_mismatch("claude", ())

    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    pinned = ("claude", ("--model", "gpt-6.1-terra"))
    monkeypatch.setattr(quota_select, "active_override", lambda _role, **_kw: pinned)
    calls: list[list[str]] = []
    runner = _fake_runner({}, calls)
    options = dispatch_worker.DispatchOptions(str(repo), "Install", "investigate")
    with pytest.raises(quota_select.OverrideError, match=r"gpt-6\.1-terra is a codex"):
        _ = dispatch_worker.dispatch_worker(options, runner=runner)
    assert not any(
        c[:2] in (["workspace", "create"], ["agent", "start"]) for c in calls
    )


def test_batch_collects_independent_failures(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import io
    import sys

    from agent_ops import dispatch_cli

    started = threading.Barrier(2)

    def submit(row: list[str]) -> tuple[int, str, str]:
        _ = started.wait(timeout=3)
        if row[0] == "blocked":
            return 1, "", "overlap"
        return 0, '{"status":"queued","queue_id":"q-one"}\nqueued', ""

    monkeypatch.setattr(sys, "stdin", io.StringIO('[["blocked","a"],["ready","b"]]'))
    monkeypatch.setattr(dispatch_cli, "_dispatch_one", submit)
    assert dispatch_cli.cmd_batch() == 1
    results = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert {r["index"]: r["exit_code"] for r in results} == {0: 1, 1: 0}
    assert {r["index"]: r["status"] for r in results} == {0: "failed", 1: "queued"}
    assert next(r for r in results if r["index"] == 1)["queue_id"] == "q-one"


def test_parallel_startup_excludes_landing_and_other_reservations(
    tmp_path: Path,
) -> None:
    from agent_ops.dispatch_worktree_store import dispatch_lock

    with dispatch_lock(tmp_path, tmp_path, shared=True):
        with (
            dispatch_lock(tmp_path, tmp_path, admission=True),
            pytest.raises(BlockingIOError),
            dispatch_lock(tmp_path, tmp_path, admission=True, fail_fast=True),
        ):
            pass
        with (
            dispatch_lock(tmp_path, tmp_path, shared=True, fail_fast=True),
            pytest.raises(BlockingIOError),
            dispatch_lock(tmp_path, tmp_path, fail_fast=True),
        ):
            pass

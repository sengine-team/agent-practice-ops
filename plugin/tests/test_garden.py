"""Tests for the ``agent-ops garden`` digest and Herdr pointer wake alert."""

from __future__ import annotations

import json
import os
import subprocess
from dataclasses import replace
from threading import Barrier
from typing import TYPE_CHECKING

import pytest
from agent_ops import (
    adhoc,
    brief_store,
    briefs,
    cli,
    division_pause,
    divisions,
    garden,
    garden_cli,
    garden_host,
    garden_plans,
    garden_report,
    garden_repos,
    garden_scan,
    handoffs,
    paths,
    runs,
    sidecars,
    wake,
)
from agent_ops.commands import NOT_FOUND, CommandResult, make_runner
from agent_ops.garden_comms import scan_comms
from agent_ops.garden_providers import scan_providers
from agent_ops.garden_scan import GardenScope, RepoScan, collect_findings, scan_events

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path


@pytest.fixture(autouse=True)
def _isolate_providers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("AGENT_RUNS_BIN_DIR", str(tmp_path / "bin"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))


def test_garden_counts_dated_ledger_transitions_in_linked_worktree(
    tmp_path: Path,
) -> None:
    git = make_runner("git")
    repo = tmp_path / "repo"
    tree = tmp_path / "linked"
    assert git(["init", "-q", str(repo)]).returncode == 0
    assert (
        git(
            [
                "-C",
                str(repo),
                "-c",
                "user.name=Test",
                "-c",
                "user.email=test@example.invalid",
                "commit",
                "-qm",
                "base",
                "--allow-empty",
            ]
        ).returncode
        == 0
    )
    assert git(["-C", str(repo), "worktree", "add", "-qd", str(tree)]).returncode == 0
    runs.create_run(runs.Run("r-demo", "Goal", 1, 5000, 100, 1, units_repo=str(tree)))
    folder = repo / ".git" / "agent-ops" / "r-demo"
    folder.mkdir(parents=True)
    (folder / "ledger.jsonl").write_text(
        '{"time":9,"kind":"stall","unit":"old"}\n'
        '{"time":10,"kind":"stall","unit":"old"}\n'
        '{"ts":11,"kind":"stall","unit":"undated"}\n'
        '{"time":10,"kind":"stall","unit":"a"}\n'
        '{"time":11,"kind":"stall","unit":"a"}\n'
        '{"time":12,"kind":"stall","unit":"b"}\n'
        '{"time":13,"kind":"progress","unit":"a"}\n'
        '{"time":14,"kind":"stall","unit":"a"}\n'
        '{"time":15,"kind":"block","unit":"a"}\n'
        '{"time":16,"kind":"merge-failed","unit":"a"}\n'
        '{"time":17,"kind":"blocked","unit":"a"}\n'
        '{"time":18,"kind":"merging","unit":"a"}\n'
        '{"time":19,"kind":"merge-failed","unit":"a"}\n'
        '{"time":21,"kind":"blocked","unit":"future"}\n',
        encoding="utf-8",
    )
    digest = garden.run_garden(
        garden.GardenOptions(since="10s", repos=(tree,)),
        now=20,
        nightly_dir=tmp_path / "missing",
        exec_fn=lambda *_args: CommandResult(0, "", ""),
    )
    assert digest.findings == (
        "ledger (r-demo): stall x3, blocked x1, merge-failed x1",
    )


def test_repo_scans_overlap_and_keep_report_order(tmp_path: Path) -> None:
    repos = tuple(tmp_path / f"repo-{index}" for index in range(4))
    for repo in repos:
        (repo / ".git").mkdir(parents=True)
    alias = tmp_path / "alias"
    alias.symlink_to(repos[0], target_is_directory=True)
    ready = Barrier(4, timeout=2)

    def scan(repo: Path) -> list[str]:
        _ = ready.wait()
        return [repo.name]

    found = [
        line
        for _, _, _, lines in garden_report.scan_grouped((*repos, alias), {}, scan)
        for line in lines
    ]
    assert found == [repo.name for repo in repos]


def test_run_garden_queues_digest_without_prompting_a_live_desk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.delenv("AGENT_OPS_HOST_REPO", raising=False)
    events = tmp_path / "events.jsonl"
    ev = '{"ts":4950,"kind":"tick-spawn-failed"}\n{"ts":4960,"kind":"tick-spawn-failed"}\n{"ts":10,"kind":"hook-error"}\n'
    events.write_text(ev, encoding="utf-8")
    repo = tmp_path / "demo-repo"
    (repo / ".git").mkdir(parents=True)
    (repo / "agent-practice-sprawl.toml").touch()
    (repo / "agent-practice-docs.toml").touch()
    nightly = tmp_path / "nightly"
    nightly.mkdir()
    monkeypatch.setenv("AGENT_OPS_NIGHTLY_REVIEW_DIR", str(nightly))
    (nightly / "2026-12-08.md").write_text("VERDICT: CHECK - fix\n", encoding="utf-8")
    hdir = tmp_path / "state" / "agent-ops" / "handoffs"
    hdir.mkdir(parents=True)
    h_json = '[{"id":"h-old","division":"scans","title":"Mirror lag","message":"Check mirror","created":1000.0,"delivered":null,"done":null}]'
    (hdir / "scans.json").write_text(h_json, encoding="utf-8")

    sent: list[list[str]] = []
    agents = [
        {"name": "oversee", "agent_status": "idle", "focused": True},
        {"name": "ovr-pd", "agent_status": "blocked", "pane_id": "w2:p1"},
        {"name": "ar-1234-u1", "agent_status": "blocked", "pane_id": "w1:p2"},
    ]
    replies = {
        "agent-practice-sprawl": CommandResult(1, "2 fail, 3 warn (enforce)", ""),
        "agent-practice-docs": CommandResult(1, "", "broken link"),
        "herdr": CommandResult(0, json.dumps({"result": {"agents": agents}}), ""),
        "systemctl": CommandResult(0, "broken.service loaded failed failed Bad\n", ""),
    }

    def fake_exec(argv: Sequence[str], _cwd: Path | None) -> CommandResult:
        cmd = list(argv)
        if cmd[:3] == ["herdr", "agent", "prompt"]:
            sent.append(cmd)
            return CommandResult(0, "ok", "")
        if cmd[:3] == ["herdr", "agent", "read"]:
            msg = "Requesting permission for:\n   tools/upgrade/ship v3.4.2\n"
            return CommandResult(0, msg, "")
        return replies.get(cmd[0], CommandResult(0, "", ""))

    _ = adhoc.record_pre_tool(
        str(repo), "tools/upgrade/ship v3.4.2", host="agy", session_id="s1", now=4975.0
    )
    opts = garden.GardenOptions(since="1h", repos=(repo,), notify=True, wake=True)
    res = garden.run_garden(opts, now=5000.0, events_path=events, exec_fn=fake_exec)
    assert res.notified is True
    assert res.report_path.is_file()
    joined = "\n".join(res.findings)
    assert "hook-error" not in joined
    needles = (
        "tick-spawn-failed x2",
        "demo-repo: sprawl 2 fail",
        "demo-repo: agent-practice-docs",
        "VERDICT: CHECK",
        "blocked agent ar-1234-u1 (w1:p2) — permission prompt: tools/upgrade/ship v3.4.2",
        "herdr: blocked leader ovr-pd",
        "handoff: stuck >30m [scans] h-old",
        "adhoc (demo-repo): repo-script x1",
        "failed user unit broken.service (repo: unknown)",
    )
    assert all(n in joined for n in needles)
    assert not sent


def test_run_garden_clean_skips_notification(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    calls: list[list[str]] = []

    def fake_exec(argv: Sequence[str], _cwd: Path | None) -> CommandResult:
        calls.append(list(argv))
        return CommandResult(0, "" if argv[0] == "systemctl" else "0 fail, 0 warn", "")

    opts = garden.GardenOptions(since="24h", repos=(tmp_path,), notify=True)
    missing = tmp_path / "missing"
    res = garden.run_garden(
        opts, now=1000.0, events_path=missing, nightly_dir=missing, exec_fn=fake_exec
    )
    assert res.findings == ()
    assert res.notified is False
    assert "No actionable findings." in res.markdown
    assert not any(c[:3] == ["herdr", "agent", "prompt"] for c in calls)


def test_scan_systemd_failed_attributes_host_provider_units(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
    hp = tmp_path / ".local/share/agent-practices/host-providers"
    target = hp / "agent-practice-ops/b03a2a0/plugin/systemd/s.service"
    target.parent.mkdir(parents=True)
    target.touch()
    link = tmp_path / ".config/systemd/user/agent-oversee-startup.service"
    link.parent.mkdir(parents=True)
    link.symlink_to(target)
    git_repo = tmp_path / "custom-repo"
    (git_repo / ".git").mkdir(parents=True)
    _ = (git_repo / ".git" / "HEAD").write_text("ref: refs/heads/master\n")
    git_unit = git_repo / "custom.service"
    git_unit.touch()
    xdg_u = tmp_path / "xdg/agent-practices/host-providers/agent-practice-docs/r1/u.s"
    proj = tmp_path / "checkouts"
    host = str(proj / "host-settings")
    monkeypatch.setenv("AGENT_OPS_HOST_REPO", host)
    direct_u = hp / "agent-practice-builds/abc/u.service"
    (proj / "sample-corpus").mkdir(parents=True)
    managed = tmp_path / ".config/systemd/user/demo-sync.service"
    managed.write_text("# Managed by sample-corpus/epub_sync\n[Unit]\n")
    stale = tmp_path / ".config/systemd/user/gone.service"
    stale.write_text("# Managed by no-such-repo/x\n")
    startup = f"{link}\n{{ path=/bin/sh }}\n"
    cases = {
        "startup.service": (startup, f"{proj}/agent-practice-ops"),
        "direct.service": (f"{direct_u}\n", f"{proj}/agent-practice-builds"),
        "xdg.service": (f"{xdg_u}\n", f"{proj}/agent-practice-docs"),
        "git.service": (f"{git_unit}\n", str(git_repo.resolve())),
        "shallow.service": (f"{hp}/agent-practice-ops/stray.service\n", host),
        "fallback.service": ("/usr/lib/systemd/user/other.service\n", host),
        "managed.service": (
            f"{{ path=/usr/bin/python3 }}\n{managed}\n",
            f"{proj}/sample-corpus",
        ),
        "stale.service": (f"{stale}\n", host),
    }
    failed = "".join(f"{u} loaded failed failed x\n" for u in cases)

    def fake_run(argv: Sequence[str], _cwd: Path | None) -> CommandResult:
        out = failed if "--failed" in argv else cases[argv[-1]][0]
        return CommandResult(0, out, "")

    want = [f"systemd: failed user unit {u} (repo: {r})" for u, (_, r) in cases.items()]
    assert garden_host.scan_systemd_failed(fake_run) == want


def test_scan_systemd_failed_resets_anonymous_systemd_run_units() -> None:
    anon = "run-p2629454-i11019357.service"
    failed = (
        f"{anon} loaded failed failed x\n"
        "restic-backup.service loaded failed failed x\n"
        "run-p9-i8.scope loaded failed failed x\n"
    )
    calls: list[tuple[str, ...]] = []

    def fake_run(argv: Sequence[str], _cwd: Path | None) -> CommandResult:
        calls.append(tuple(argv))
        if "--failed" in argv:
            return CommandResult(0, failed, "")
        if "reset-failed" in argv:
            return CommandResult(0, "", "")
        return CommandResult(0, "/usr/bin/false\n", "")

    got = garden_host.scan_systemd_failed(fake_run)
    assert got == [
        "systemd: failed user unit restic-backup.service (repo: unknown)",
        "systemd: failed user unit run-p9-i8.scope (repo: unknown)",
    ]
    assert ("systemctl", "--user", "reset-failed", "--", anon) in calls
    assert not any(call[-1] == anon and "show" in call for call in calls)


def test_scan_systemd_failed_keeps_anonymous_unit_when_reset_fails() -> None:
    unit = "run-p1-i2.service"

    def fake_run(argv: Sequence[str], _cwd: Path | None) -> CommandResult:
        if "--failed" in argv:
            return CommandResult(0, f"{unit} loaded failed failed x\n", "")
        if "reset-failed" in argv:
            return CommandResult(1, "", "not loaded")
        return CommandResult(0, "\n", "")

    got = garden_host.scan_systemd_failed(fake_run)
    assert got == [f"systemd: failed user unit {unit} (repo: unknown)"]


def test_scan_systemd_failed_skips_reset_when_the_failed_list_fails() -> None:
    calls: list[tuple[str, ...]] = []

    def fake_run(argv: Sequence[str], _cwd: Path | None) -> CommandResult:
        calls.append(tuple(argv))
        return CommandResult(1, "run-p1-i2.service loaded failed failed x\n", "")

    assert garden_host.scan_systemd_failed(fake_run) == []
    assert not any("reset-failed" in call for call in calls)


def test_dry_run_garden_reports_anonymous_units_without_reset(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    unit = "run-p3-i4.service"
    calls: list[tuple[str, ...]] = []

    def fake_exec(argv: Sequence[str], _cwd: Path | None) -> CommandResult:
        calls.append(tuple(argv))
        if argv[:1] == ["systemctl"] and "--failed" in argv:
            return CommandResult(0, f"{unit} loaded failed failed x\n", "")
        if argv[:1] == ["systemctl"]:
            return CommandResult(0, "\n", "")
        return CommandResult(0, "0 fail, 0 warn", "")

    missing = tmp_path / "missing"
    opts = garden.GardenOptions(since="24h", repos=(tmp_path,), dry_run=True)
    res = garden.run_garden(
        opts, now=1000.0, events_path=missing, nightly_dir=missing, exec_fn=fake_exec
    )
    assert f"systemd: failed user unit {unit}" in "\n".join(res.findings)
    assert not any("reset-failed" in call for call in calls)


def test_garden_rolls_up_briefs_and_stalled_handoffs_by_division(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = tmp_path / "state"
    monkeypatch.setenv("XDG_STATE_HOME", str(state))
    config = tmp_path / "config" / "agent-ops" / "config.toml"
    config.parent.mkdir(parents=True)
    config.write_text('[divisions.alpha]\nshort = "a"\n[divisions.beta]\nshort = "b"\n')
    item = handoffs.add_handoff(
        handoffs.HandoffInput("alpha", "Needs action", "M"), now=1
    )
    handoffs.write_handoffs(
        handoffs.division_file("alpha"), [replace(item, delivered=100)]
    )

    brief = briefs.add_brief(
        briefs.BriefInput("alpha", "Check corpus", "Verify batch 4"), now=100
    )

    def fake_exec(_argv: Sequence[str], _cwd: Path | None) -> CommandResult:
        return CommandResult(0, "", "")

    def digest(division: str | None = None) -> garden.GardenDigest:
        return garden.run_garden(
            garden.GardenOptions(repos=(tmp_path,), division=division),
            now=1900,
            nightly_dir=tmp_path / "missing",
            exec_fn=fake_exec,
        )

    general = digest()
    assert all(entry in general.markdown for entry in (item.id, brief.id))
    folder = state / "agent-ops" / "garden"
    assert (folder / "latest.md").read_text() == general.markdown
    alpha = (folder / "divisions" / "alpha.md").read_text()
    beta = (folder / "divisions" / "beta.md").read_text()
    assert all(entry in alpha and entry not in beta for entry in (item.id, brief.id))
    assert item.id in digest("alpha").markdown


def _json_ok(payload: object) -> CommandResult:
    return CommandResult(0, json.dumps(payload), "")


def _write(path: Path, body: str | bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(body if isinstance(body, bytes) else body.encode())


def test_collect_findings_reads_comms_and_refused_acks_without_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = paths.state_dir()
    _write(paths.config_file(), '[divisions.omarchy]\nshort = "omarchy"\n')
    now, pdir, idir = 20_000.0, state / "handoffs/pointers", state / "handoffs/inbox"
    for name, text, age in (
        ("omarchy.pointer", "omarchy", 2000.0),
        ("orphan.pointer", "ghost", 2500.0),
        ("fresh.pointer", "omarchy", 600.0),
    ):
        _write(mark := pdir / name, text)
        os.utime(mark, (now - age, now - age))
    specs = (
        ("h-1", 7300, None),
        ("h-2", 9000, None),
        ("h-3", 1000, None),
        ("h-4", 9000, now - 100),
    )
    b = {"division": "agent:omarchy", "title": "t", "message": "m", "inbox": True}
    rows = [{**b, "id": i, "created": now - a, "delivered": d} for i, a, d in specs]
    _write(idir / "agent:omarchy.json", json.dumps(rows))
    worker = {**rows[2], "id": "h-w", "division": "agent:worker-1"}
    _write(idir / "agent:worker-1.json", json.dumps([worker]))
    _write(
        state / "events.jsonl",
        '{"ts":19990,"kind":"handoff-ack-refused"}\n{"ts":19995,"kind":"tick-spawn-pending"}\n',
    )
    divs = divisions.load_divisions()
    scope = GardenScope("1970-01-01", now, now - 3600, divs, None, (), None)
    before = {p: p.read_bytes() if p.is_file() else None for p in state.rglob("*")}

    def read_only(argv: Sequence[str], _cwd: Path | None) -> CommandResult:
        assert argv[0] == "systemctl" or (argv[0] == "herdr" and argv[2] == "list")
        return CommandResult(0)

    digest = collect_findings(garden.GardenOptions(), scope, read_only)
    assert {
        p: p.read_bytes() if p.is_file() else None for p in state.rglob("*")
    } == before
    joined = "\n".join(digest.findings)
    want = (
        "comms: stale pointer >30m [omarchy] target=omarchy (desk ovr-omarchy)",
        "comms: stale pointer >30m [orphan] target=ghost (no desk)",
        "comms: unacked inbox >2h [agent:omarchy] x2",
        "comms: split inbox [agent:omarchy] resolves to division omarchy",
        "events: handoff-ack-refused x1",
    )
    assert all(line in joined for line in want)
    bad = ("[fresh]", "agent:worker-1", "tick-spawn-pending")
    assert not any(b in joined for b in bad)
    seen = handoffs.list_handoffs("omarchy", inbox=True)
    assert [i.id for i in seen] == ["h-2", "h-1", "h-3"]
    assert all(handoffs.acknowledge(i, now=now) for i in seen)
    assert set(want[2:4]).isdisjoint(scan_comms(state, divs, now=now))
    assert not (scan_comms(tmp_path, divs, now=now) + scan_events(tmp_path, 0.0))


def test_scan_herdr_panes_drops_agy_sessions_and_unreadable() -> None:
    labels = ("oversee", "sys:ovr", "chat", "practice:ao", "books:ovr")
    ws = [{"workspace_id": f"w{i}", "label": lb} for i, lb in enumerate(labels, 1)]
    ks = ("pane_id", "workspace_id", "label", "agent", "agent_status", "agent_session")
    specs = (
        ("w1:p1", "w1", "oversee", "claude", "unknown", None),
        ("w2:p9", "w2", "sys:ovr-int-x", None, "unknown", None),
        ("w3:p1", "w3", "chat-int-a", "", "idle", None),
        ("w3:p2", "w3", "chat-int-b", "agy", "idle", None),
        ("w4:p1", "w4", "worker", None, "unknown", None),
        ("w4:p2", "w4", "w-agy", "agy", "working", None),
        ("w5:p2", "w5", "books:ovr", None, "", None),
        ("w5:p3", "w5", "books:ovr-sleeping", None, "", None),
        ("w4:p3", "w4", "w-ok", "agy", "working", {"value": "s1"}),
    )
    panes = [dict(zip(ks, row, strict=True)) for row in specs]

    def fake_run(argv: Sequence[str], _cwd: Path | None) -> CommandResult:
        if argv[:3] == ["herdr", "pane", "list"]:
            return _json_ok({"result": {"panes": panes}})
        if argv[:3] == ["herdr", "workspace", "list"]:
            return _json_ok({"result": {"workspaces": ws}})
        return CommandResult(0, "", "")

    scan_p = garden_host.scan_herdr_panes
    found = scan_p(fake_run)
    assert set(found) == {
        "herdr: pane drop in oversee oversee (w1:p1) — status unknown",
        "herdr: pane drop in sys:ovr sys:ovr-int-x (w2:p9) — no agent",
        "herdr: pane drop in chat chat-int-a (w3:p1) — no agent",
        "herdr: pane drop in books:ovr books:ovr (w5:p2) — no agent",
        "herdr: agy panes missing agent_session x2",
    }
    ok_p = {**panes[-1], "workspace_id": "w1"}
    ok_res = _json_ok({"result": {"panes": [ok_p], "workspaces": ws}})
    assert scan_p(lambda *_a: ok_res) == []
    bad = (CommandResult(0, "not-json", ""), CommandResult(1, "", "err"))
    assert all(scan_p(lambda *_a, item=item: item) == [] for item in bad)


def test_scan_providers_parity_skills_old_copies_and_unreadable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rev_cur, rev_used, rev_old = "a" * 40, "b" * 40, "c" * 40
    root = tmp_path / "data/agent-practices/host-providers/agent-practice-ops"
    snap, agy_copy = root / rev_cur, tmp_path / "agy-installed"
    files = (
        ("scripts/agent-ops", "#!/bin/sh\n"),
        ("skills/oversee/SKILL.md", "x" * 23_343),
        ("skills/small/SKILL.md", "ok"),
    )
    for rel, body in files:
        _write(snap / "plugin" / rel, body)
        _write(agy_copy / rel, body)
    _write(snap / "plugin/hooks/hooks.json", "{}")
    (tmp_path / "bin").mkdir(parents=True)
    (tmp_path / "bin/agent-ops").symlink_to(snap / "plugin/scripts/agent-ops")
    cx = root / "codex/agent-practice-ops-local-deadbeef"
    _write(cx / "plugin/scripts/agent-ops", "#!/bin/sh\n")
    _write(cx / "plugin/.codex-plugin/plugin.json", '{"version":"0.1.0+local"}')
    mk, scan_pr = "agent-practice-ops-local", scan_providers
    in_sync = {
        "claude": _json_ok([{"name": mk, "path": str(snap)}]),
        "grok": _json_ok([{"name": "agent-ops", "source": str(snap / "plugin")}]),
        "agy": _json_ok(
            [{"name": "agent-ops", "source": "antigravity", "path": str(agy_copy)}]
        ),
        "codex": _json_ok({"marketplaces": [{"name": cx.name, "root": str(cx)}]}),
    }
    assert scan_pr(lambda a, _: in_sync[a[0]]) == [
        "skills: oversee/SKILL.md is 23,343 bytes (>22,800; 95% of 24,000)"
    ]
    _write(snap / "plugin/skills/oversee/SKILL.md", "x" * 22_800)
    _write(agy_copy / "skills/oversee/SKILL.md", "x" * 22_800)
    assert scan_pr(lambda a, _: in_sync[a[0]]) == []
    _write(agy_copy / "skills/small/SKILL.md", "stale")
    assert scan_pr(lambda a, _: in_sync[a[0]]) == [
        f"providers: agy differs from {rev_cur[:12]}"
    ]
    for p in (
        root / rev_used / "f",
        root / rev_old / "f",
        root / "agy" / rev_old / "g",
    ):
        _write(p, b"z" * 2048)
    drifted = {
        "claude": _json_ok([{"name": mk, "path": str(root / rev_used)}]),
        "grok": CommandResult(NOT_FOUND, "", "not found"),
        "agy": CommandResult(0, "not-json", ""),
        "codex": _json_ok({"marketplaces": []}),
    }
    assert set(scan_pr(lambda a, _: drifted[a[0]])) == {
        f"providers: claude at {rev_used[:12]} (expected {rev_cur[:12]})",
        "providers: agy unreadable",
        f"providers: codex differs from {rev_cur[:12]}",
        "providers: 1 old snapshot(s), 1 old agy bundle(s) (4.0 KB)",
    }
    assert (root / rev_old / "f").exists()
    units = tmp_path / "config/systemd/user/default.target.wants"
    units.mkdir(parents=True)
    (units / "x.service").symlink_to(root / rev_old / "f")
    assert not [f for f in scan_pr(lambda a, _: drifted[a[0]]) if "old snapshot" in f]
    (units / "x.service").unlink()
    _write(root / ".install-revisions", f"{rev_cur} {rev_old}\n")
    assert not [f for f in scan_pr(lambda a, _: drifted[a[0]]) if "old snapshot" in f]
    monkeypatch.setenv("AGENT_RUNS_BIN_DIR", str(tmp_path / "no-bin"))
    assert scan_pr(lambda *_a: CommandResult(1, "bad", "")) == []


def test_garden_notify_wake_flushes_oversee_and_wakes_divisions_with_new_findings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from plugin.tests.test_message_pointer import Desk

    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("AGENT_OPS_NIGHTLY_REVIEW_DIR", str(tmp_path / "missing"))
    cfg = tmp_path / "config/agent-ops/config.toml"
    _write(
        cfg,
        '[divisions.alpha]\nshort = "a"\nrepo_prefixes = ["alpha-"]\n'
        '[divisions.beta]\nshort = "b"\nrepo_prefixes = ["beta-"]\n'
        '[divisions.paused]\nshort = "p"\nrepo_prefixes = ["paused-"]\n',
    )
    _ = division_pause.change(["paused"], pause=True, now=100.0)
    alpha_repo, paused_repo = tmp_path / "alpha-app", tmp_path / "paused-app"
    for r in (alpha_repo, paused_repo):
        (r / ".git").mkdir(parents=True)
        (r / "agent-practice-sprawl.toml").touch()
    _ = briefs.add_brief(briefs.BriefInput("beta", "Only brief", "No sys finding"))
    desk = Desk(tmp_path, monkeypatch)
    desk.set(name="oversee")
    monkeypatch.setattr(garden, "default_repos", lambda _n: (alpha_repo, paused_repo))
    monkeypatch.setattr(
        garden_repos,
        "scan_repo",
        lambda r, _e, **_k: RepoScan([f"{r.name}: sprawl 1 fail, 0 warn"]),
    )

    assert cli.main(["garden", "--since", "24h", "--notify", "--wake"]) == 0
    assert len(handoffs.list_handoffs("oversee", inbox=True)) == 1
    assert len(handoffs.list_handoffs("alpha", inbox=True)) == 1
    assert handoffs.list_handoffs("beta", inbox=True) == []
    assert handoffs.list_handoffs("paused", inbox=True) == []
    assert wake.pointer_mark("alpha").is_file()
    assert len(desk.prompts()) == 1
    assert "--division oversee --inbox" in desk.prompts()[0][3]

    desk.set(name="ovr-a")
    assert cli.main(["garden", "--since", "24h", "--notify", "--wake"]) == 0
    assert len(handoffs.list_handoffs("alpha", inbox=True)) == 1
    assert len(desk.prompts()) == 2
    assert "--division alpha --inbox" in desk.prompts()[1][3]

    monkeypatch.setattr(
        garden_repos,
        "scan_repo",
        lambda r, _e, **_k: RepoScan(
            [
                f"{r.name}: sprawl 1 fail, 0 warn",
                f"{r.name}: agent-practice-docs check failed",
            ]
        ),
    )
    assert cli.main(["garden", "--since", "24h", "--notify", "--wake"]) == 0
    assert len(handoffs.list_handoffs("alpha", inbox=True)) == 2
    assert len(desk.prompts()) == 3


def test_garden_escalate_cli_delivers_handoff_and_wakes_division(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from plugin.tests.test_message_pointer import Desk

    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("AGENT_OPS_NIGHTLY_REVIEW_DIR", str(tmp_path / "missing"))
    _write(
        tmp_path / "config/agent-ops/config.toml",
        '[divisions.agent-practice]\nshort = "ap"\n',
    )
    desk = Desk(tmp_path, monkeypatch)
    desk.set(name="ovr-ap")
    monkeypatch.setattr(garden, "default_repos", lambda _n: ())
    monkeypatch.setattr(garden_host, "scan_systemd_failed", lambda _r, **_k: [])
    monkeypatch.setattr(garden, "default_exec", lambda *_a: CommandResult(0, "", ""))
    _write(
        paths.events_file(),
        json.dumps({"ts": 10_000.0, "kind": "tick-spawn-failed"}) + "\n",
    )
    monkeypatch.setattr("time.time", lambda: 10_060.0)
    assert cli.main(["garden", "--since", "2h", "--escalate", "ap"], now=10_060.0) == 0
    assert handoffs.list_handoffs("agent-practice") == []
    assert desk.prompts() == []

    monkeypatch.setattr("time.time", lambda: 17_260.0)
    _write(
        paths.events_file(),
        json.dumps({"ts": 17_200.0, "kind": "tick-spawn-failed"}) + "\n",
    )
    assert cli.main(["garden", "--since", "2h", "--escalate", "ap"], now=17_260.0) == 0
    queued = [h for h in handoffs.list_handoffs("agent-practice") if not h.inbox]
    assert len(queued) == 1
    assert queued[0].id.startswith("h-garden-esc-agent-practice-")
    assert queued[0].delivered is not None
    assert len(handoffs.list_handoffs("agent-practice", inbox=True)) == 1
    assert len(desk.prompts()) == 1
    assert "--division agent-practice --inbox" in desk.prompts()[0][3]


def test_run_garden_includes_loop_health_churn_and_ttff_digest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, now, state = tmp_path / "demo", 20_000.0, paths.state_dir()
    repo.mkdir()
    k = ("dispatch_id", "repo", "created_at", "conflict_files")
    wt = [
        dict(zip(k, (i, str(repo), now - dt, ["a.py"]), strict=True))
        for i, dt in (("d-1", 600.0), ("d-2", 300.0))
    ]
    _write(state / "dispatch-worktrees.json", json.dumps(wt))
    bk = ("title", "summary", "severity", "run_id", "created")
    bv = ("gate: fail", "x", "blocker", "d-1", now - 480.0)
    _write(state / "briefs/ap.json", json.dumps([dict(zip(bk, bv, strict=True))]))
    monkeypatch.setattr(garden_repos, "scan_repo", lambda *_a, **_k: RepoScan([]))
    monkeypatch.setattr(garden_host, "scan_systemd_failed", lambda _r, **_k: [])
    opts = garden.GardenOptions(repos=(repo,), dry_run=True, prune=False)
    digest = garden.run_garden(opts, now=now, exec_fn=lambda *_a: CommandResult(0))
    assert digest.loop_health is not None
    assert digest.loop_health.ttff.sample_count == 1
    churn = "loop-health: repeated churn in demo:a.py (reversals=0, conflicts=2, 7d)"
    assert churn in digest.findings
    assert "loop-health: TTFF p50=2.0m p90=2.0m (n=1, 7d)" in digest.findings
    assert "## Loop Health (7d)" in digest.markdown


def _init_repo(path: Path) -> Path:
    assert make_runner("git")(["init", "-q", str(path)]).returncode == 0
    return path.resolve()


def _linked_worktree(main: Path, tree: Path) -> Path:
    git, at = make_runner("git"), ["-C", str(main)]
    ident = ["-c", "user.name=T", "-c", "user.email=t@x.invalid"]
    assert git([*at, *ident, "commit", "-qm", "b", "--allow-empty"]).returncode == 0
    assert git([*at, "worktree", "add", "-qd", str(tree)]).returncode == 0
    return tree.resolve()


def test_recent_run_worktrees_scan_their_main_checkout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("AGENT_OPS_PROJECTS_ROOT", str(tmp_path / "none"))
    main = _init_repo(tmp_path / "gpu-task-coordinator")
    tree = _linked_worktree(
        main, tmp_path / "gpu-task-coordinator" / ".worktrees" / "d-1"
    )
    run = runs.Run("r-1", "Goal", 1, 5000, 100, 1, repos=[str(tree)])
    run.units_repo = str(tree)
    runs.create_run(run)
    assert garden.default_repos(100.0) == (main,)


def test_explicit_repos_and_sidecars_keep_their_paths(tmp_path: Path) -> None:
    main = _init_repo(tmp_path / "repo-a")
    tree = _linked_worktree(main, tmp_path / "trees" / "d-1")
    target, repos = garden_report.scope_repos(None, {}, (tree,), (main,))
    assert (target, repos) == (None, (tree,))
    side = tmp_path / "repo-a-notes"
    _ = _init_repo(side)
    configured = {"a": sidecars.Sidecar("a", main, side)}
    assert sidecars.resolve_sidecar(main, configured) == configured["a"]
    assert sidecars.resolve_sidecar(tree, configured) is None


def test_garden_reverify_files_one_keyed_blocker_and_updates_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENT_OPS_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setattr(brief_store, "wake_brief", lambda *_a, **_k: "")
    repo = tmp_path / "repo"
    plans = repo / "docs" / "plans"
    plans.mkdir(parents=True)
    contract = (
        "---\nstatus: {status}\n---\n\n## Units\n\n| id | title |\n| --- | --- |\n"
        '| 1 | A |\n\n## Acceptance contract\n\n```toml\n[[unit]]\nid = "1"\n'
        'check = [{{ kind = "path", path = "a.txt" }}]\n```\n'
    )
    _ = (plans / "done.md").write_text(
        contract.format(status="implemented"), encoding="utf-8"
    )
    _ = (plans / "draft.md").write_text(
        contract.format(status="draft"), encoding="utf-8"
    )
    calls: list[str] = []
    verdicts = iter(("missing", "regressed"))

    def fake_verify(request: object) -> dict[str, object]:
        calls.append(str(getattr(request, "plan", "")))
        said = next(verdicts)
        return {
            "id": f"v-{said}",
            "commit": "abc",
            "units": [{"id": "1", "verdict": said}],
        }

    day = 1_800_000_000.0
    first = garden_plans.reverify_plans([repo], {}, now=day, verify=fake_verify)
    again = garden_plans.reverify_plans([repo], {}, now=day + 60, verify=fake_verify)
    second = garden_plans.reverify_plans(
        [repo], {}, now=day + 86_400, verify=fake_verify
    )

    assert calls == [str(plans / "done.md")] * 2
    assert len(first) == 1
    assert again == []
    assert len(second) == 1
    found = [
        b for b in briefs.list_briefs(include_resolved=True) if "plan-unit" in b.title
    ]
    assert len(found) == 1
    brief = found[0]
    assert brief.severity == "blocker"
    assert found[0].title == "plan-unit not shipped: docs/plans/done.md unit 1"
    assert "regressed" in brief.summary
    assert "v-regressed" in brief.summary
    assert first[0].endswith(f"({found[0].id})")
    assert second[0].endswith(f"({found[0].id})")


def test_garden_command_reverifies_plans_except_on_dry_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    digest = garden.GardenDigest(("seen",), tmp_path / "r.md", "")
    monkeypatch.setattr(garden, "run_garden", lambda _opts: digest)
    calls: list[bool] = []

    def fake(opts: garden.GardenOptions) -> list[str]:
        calls.append(opts.dry_run)
        return ["plan-verify: x"]

    monkeypatch.setattr(garden_plans, "for_garden", fake)
    out = tmp_path / "out.md"
    assert garden_cli.cmd_garden(garden.GardenOptions(dry_run=True, output=out)) == 0
    assert calls == []
    assert garden_cli.cmd_garden(garden.GardenOptions(output=out), json_out=True) == 0
    assert calls == [False]


def _implemented_repo(root: Path) -> Path:
    plans = root / "docs" / "plans"
    plans.mkdir(parents=True)
    _ = (plans / "done.md").write_text(
        "---\nstatus: implemented\n---\n\n## Units\n\n| id | title |\n| --- | --- |\n"
        '| 1 | A |\n\n## Acceptance contract\n\n```toml\n[[unit]]\nid = "1"\n'
        'check = [{ kind = "path", path = "a.txt" }]\n```\n',
        encoding="utf-8",
    )
    return root


def test_garden_reverify_stamps_per_repo_and_retries_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENT_OPS_STATE_DIR", str(tmp_path / "state"))
    woken: list[str] = []
    monkeypatch.setattr(
        brief_store, "wake_brief", lambda b, **_k: woken.append(b.id) or ""
    )
    one = _implemented_repo(tmp_path / "one")
    two = _implemented_repo(tmp_path / "two")
    calls: list[Path] = []
    fail = {"on": True}

    def fake_verify(request: object) -> dict[str, object]:
        repo = getattr(request, "repo", tmp_path)
        calls.append(repo)
        if fail["on"]:
            raise subprocess.TimeoutExpired("git", 1)
        return {
            "id": "v-1",
            "commit": "c",
            "units": [{"id": "1", "verdict": "partial"}],
        }

    day = 1_800_000_000.0
    errors = garden_plans.reverify_plans([one], {}, now=day, verify=fake_verify)
    assert len(errors) == 1
    assert "unit *" in errors[0]
    fail["on"] = False
    _ = garden_plans.reverify_plans([one], {}, now=day + 1, verify=fake_verify)
    _ = garden_plans.reverify_plans([one, two], {}, now=day + 2, verify=fake_verify)
    assert calls == [one, one, two]
    _ = garden_plans.reverify_plans([one], {}, now=day + 86_400, verify=fake_verify)
    unit_briefs = [
        b for b in briefs.list_briefs() if b.title.endswith("done.md unit 1")
    ]
    assert len(unit_briefs) == 2
    assert len(woken) == 3


def test_sprawl_intake_keyed_by_rule_and_division(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENT_OPS_PROJECTS_ROOT", str(tmp_path))
    config = tmp_path / "config/agent-ops/config.toml"
    config.parent.mkdir(parents=True)
    _ = config.write_text(
        '[divisions.alpha]\nshort = "a"\nrepo_prefixes = ["alpha-"]\n', encoding="utf-8"
    )
    repos = (tmp_path / "alpha-one", tmp_path / "alpha-two")
    for repo in repos:
        (repo / ".git").mkdir(parents=True)
        (repo / ".agent-practice-sprawl").mkdir()
        _ = (repo / "agent-practice-sprawl.toml").write_text("", encoding="utf-8")
        entry = {"accepted": "2026-12-01", "expires": "2027-03-01"}
        _ = (repo / ".agent-practice-sprawl/baseline.json").write_text(
            json.dumps({"sections": {"edges": {f"{repo.name}-edge": entry}}}),
            encoding="utf-8",
        )

    def fake_exec(argv: Sequence[str], cwd: Path | None) -> CommandResult:
        del argv, cwd
        return CommandResult(0, '{"findings": []}')

    now = 1_800_000_000.0
    opts = garden.GardenOptions(prune=True)
    _ = garden.run_garden(opts, now=now, exec_fn=fake_exec)
    _ = garden.run_garden(opts, now=now + 60, exec_fn=fake_exec)

    (item,) = [h for h in handoffs.list_handoffs("alpha") if not h.inbox]
    assert "accepted-debt in alpha" in item.title
    assert all(f"{repo.name}-edge" in item.message for repo in repos)

    one = garden.GardenOptions(prune=True, repos=(repos[0],))
    _ = garden.run_garden(one, now=now + 120, exec_fn=fake_exec)
    (again,) = [h for h in handoffs.list_handoffs("alpha") if not h.inbox]
    assert (again.id, again.message) == (item.id, item.message)


def test_garden_scan_skips_upstream_and_excluded_unpushed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    mine, vendor, quiet = (tmp_path / name for name in ("mine", "vendor", "quiet"))
    for repo in (mine, vendor, quiet):
        _old_unpushed_repo(repo)
    monkeypatch.setattr(garden_report, "is_upstream", lambda path: path == vendor)
    monkeypatch.setattr(garden_report, "recurrence_exclusions", lambda: {quiet})
    scope = GardenScope("d", 0, 0, {}, None, (mine, vendor, quiet), None)
    cfg = garden_report.GardenOptions(archive_scan=True)

    [row] = garden_scan._inventory(scope, {}, cfg, {})

    assert row.startswith("unpushed (mine)")


def _old_unpushed_repo(repo: Path) -> None:
    """A master one day-old commit ahead of its tracking ref."""
    env = {**os.environ, "GIT_COMMITTER_DATE": "1000000000 +0000"}
    base = ["git", "-C", str(repo), "-c", "user.name=T", "-c", "user.email=t@e.invalid"]
    _ = subprocess.run(["git", "init", "-q", "-b", "master", str(repo)], check=True)
    for args in (
        ("commit", "-qm", "pushed", "--allow-empty"),
        ("update-ref", "refs/remotes/origin/master", "HEAD"),
        ("commit", "-qm", "old", "--allow-empty"),
    ):
        _ = subprocess.run([*base, *args], env=env, check=True)


def test_each_recipient_is_told_of_an_unpushed_repo_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("STATE", "CONFIG", "DATA"):
        monkeypatch.setenv(f"XDG_{name}_HOME", str(tmp_path / name))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    _write(
        paths.config_file(),
        '[divisions.alpha]\nshort = "a"\nrepo_prefixes = ["alpha-"]\n'
        '[divisions.beta]\nshort = "b"\nrepo_prefixes = ["beta-"]\n',
    )
    alpha, beta = tmp_path / "alpha-repo", tmp_path / "beta-repo"
    for repo in (alpha, beta):
        _old_unpushed_repo(repo)
    told: list[tuple[str, str]] = []
    failing = {"beta"}

    def notify_oversee(summary: str, *_args: object, **_kwargs: object) -> bool:
        told.append(("oversee", summary))
        return "oversee" not in failing

    def wake_agent(
        target: str, body: str, *, division: str, **_kwargs: object
    ) -> wake.WakeResult:
        told.append((division, body))
        return wake.WakeResult("failed" if division in failing else "queued", target)

    monkeypatch.setattr(garden_host, "notify_oversee", notify_oversee)
    monkeypatch.setattr(wake, "wake_agent", wake_agent)
    opts = garden.GardenOptions(repos=(alpha, beta), archive_scan=True, notify=True)

    def run() -> dict[str, list[str]]:
        """Which repositories each recipient's message named on this run."""
        told.clear()
        digest = garden.run_garden(opts, exec_fn=lambda *_a: CommandResult(0))
        assert any(line.startswith("unpushed (") for line in digest.findings)
        return {
            who: [r for r in ("alpha-repo", "beta-repo") if f"unpushed ({r})" in body]
            for who, body in told
            if "unpushed (" in body
        }

    both = ["alpha-repo", "beta-repo"]
    assert run() == {"oversee": both, "alpha": ["alpha-repo"], "beta": ["beta-repo"]}
    assert run() == {"beta": ["beta-repo"]}
    assert run() == {"beta": ["beta-repo"]}
    failing.clear()
    assert run() == {"beta": ["beta-repo"]}
    assert run() == {}

    git = ["git", "-C", str(alpha)]
    _ = subprocess.run(
        [*git, "update-ref", "refs/remotes/origin/master", "HEAD"], check=True
    )
    _ = garden.run_garden(opts, exec_fn=lambda *_a: CommandResult(0))
    _ = subprocess.run(
        [*git, "update-ref", "refs/remotes/origin/master", "HEAD^"], check=True
    )
    assert run() == {"oversee": ["alpha-repo"], "alpha": ["alpha-repo"]}


@pytest.mark.parametrize("pushed", ["x", "y"])
def test_clones_with_the_same_row_are_all_recorded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pushed: str
) -> None:
    for name in ("STATE", "CONFIG", "DATA"):
        monkeypatch.setenv(f"XDG_{name}_HOME", str(tmp_path / name))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    repos = tuple(tmp_path / side / "clone" for side in ("x", "y"))
    for repo in repos:
        repo.parent.mkdir()
        _old_unpushed_repo(repo)
    told: list[str] = []

    def notify_oversee(summary: str, *_args: object, **_kwargs: object) -> bool:
        told.append(summary)
        return True

    monkeypatch.setattr(garden_host, "notify_oversee", notify_oversee)
    opts = garden.GardenOptions(repos=repos, archive_scan=True, notify=True)
    _ = garden.run_garden(opts, exec_fn=lambda *_a: CommandResult(0))
    assert "unpushed (clone)" in told[-1]
    git = ["git", "-C", str(tmp_path / pushed / "clone")]
    _ = subprocess.run(
        [*git, "update-ref", "refs/remotes/origin/master", "HEAD"], check=True
    )
    told.clear()

    _ = garden.run_garden(opts, exec_fn=lambda *_a: CommandResult(0))

    assert not any("unpushed (clone)" in summary for summary in told)

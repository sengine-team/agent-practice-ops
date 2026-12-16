"""Tests for build-mode git worktree isolation, deterministic merge, and conflicts."""

from __future__ import annotations

import json
import re
import shlex
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from _prebrief_helpers import receipt_verifier
from agent_ops import (
    briefs,
    cli_parallel,
    dispatch_worker,
    dispatch_worktree,
    garden,
    merge_holds,
)
from agent_ops.commands import CommandResult, make_runner

if TYPE_CHECKING:
    from collections.abc import Sequence


def _git(repo: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True
    )
    return done.stdout.strip()


def _commit_file(repo: Path, name: str, text: str, msg: str) -> None:
    _ = (repo / name).write_text(text, encoding="utf-8")
    _ = _git(repo, "add", name)
    _ = _git(repo, "commit", "-m", msg)


def _init_repo(repo: Path, branch: str = "main") -> None:
    repo.mkdir(parents=True, exist_ok=True)
    for cmd in (
        ("init", "-b", branch),
        ("config", "user.name", "T"),
        ("config", "user.email", "t@e"),
    ):
        _ = _git(repo, *cmd)
    _commit_file(repo, "app.txt", "line1\nline2\n", "initial")


def _herdr_stub(agents: list[dict[str, object]], calls: list[list[str]] | None = None):
    root = {"result": {"root_pane": {"workspace_id": "w1", "pane_id": "w1:p1"}}}
    replies = {
        ("agent", "list"): json.dumps({"result": {"agents": agents}}),
        ("workspace", "list"): json.dumps({"result": {"workspaces": []}}),
        ("workspace", "create"): json.dumps(root),
    }

    def run(args: Sequence[str]) -> CommandResult:
        cmd = list(args)
        if calls is not None:
            calls.append(cmd)
        return CommandResult(0, replies.get(tuple(cmd[:2]), "{}"), "")

    return run


def _setup_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    cfg = tmp_path / "cfg" / "agent-ops"
    cfg.mkdir(parents=True)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "st"))
    monkeypatch.delenv("AGENT_OPS_STATE_DIR", raising=False)
    toml = '[divisions.agent-practice]\nshort = "ap"\nrepo_prefixes = ["agent-practice-"]\n'
    _ = (cfg / "config.toml").write_text(toml, encoding="utf-8")
    return tmp_path / "st" / "agent-ops"


def _file_result(
    repo: Path,
    run_id: str,
    severity: briefs.Severity = "info",
    *,
    now: float | None = None,
    division: str = "agent-practice",
    title: str = "gate: pass",
    summary: str = "Test gate finished",
    bind: bool = True,
) -> briefs.Brief:
    text = summary
    if bind:
        try:
            tip = _git(repo, "rev-parse", f"refs/heads/dispatch/{run_id}")
        except subprocess.CalledProcessError:
            tip = ""
        if (
            tip
            and re.search(rf"(?i)commit:\s*{re.escape(tip)}(?![0-9a-f])", text) is None
        ):
            text = f"{text}\ncommit: {tip}"
    return briefs.add_brief(
        briefs.BriefInput(division, title, text, severity, repo.name, run_id),
        now=now,
    )


def _feature_worktree(
    repo: Path, state: Path, dispatch_id: str, agent: str, filename: str = "feature.txt"
) -> dispatch_worktree.DispatchWorktree:
    rec = dispatch_worktree.prepare_build_worktree(
        repo, dispatch_id, "agent-practice", agent, state_dir=state
    )
    assert rec is not None
    _commit_file(Path(rec.worktree), filename, "feature\n", "add feature")
    return rec


def test_dispatch_worker_isolates_build_and_keeps_readonly_in_main(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = _setup_env(tmp_path, monkeypatch)
    monkeypatch.setenv("AGENT_OPS_DIVISION", "sys")
    repo = tmp_path / "agent-practice-demo"
    _init_repo(repo)
    calls: list[list[str]] = []
    res = dispatch_worker.dispatch_worker(
        dispatch_worker.DispatchOptions(str(repo), "Brief division sys", mode="build"),
        runner=_herdr_stub([], calls),
    )
    assert res.error == ""
    records = dispatch_worktree.load_worktrees(state)
    assert len(records) == 1
    rec, wt = records[0], Path(records[0].worktree)
    assert wt.is_dir()
    assert (rec.branch, rec.status) == (f"dispatch/{rec.dispatch_id}", "active")
    assert ".worktrees/" in (repo / ".git/info/exclude").read_text("utf-8")
    assert not (repo / ".gitignore").exists()
    ws = next(c for c in calls if c[:2] == ["workspace", "create"])
    assert ws[ws.index("--cwd") + 1] == str(wt)
    assert rec.division == "agent-practice"
    assert {
        f"AGENT_OPS_DIVISION={rec.division}",
        f"AGENT_OPS_WORKTREE={wt}",
        f"AGENT_OPS_BRANCH={rec.branch}",
        f"AGENT_OPS_MAIN_REPO={repo}",
    } <= set(ws)
    p = next(c for c in calls if c[:2] == ["agent", "prompt"])
    body = Path(p[3].removeprefix("Read ").removesuffix(" and follow it.")).read_text(
        "utf-8"
    )
    toks = (str(wt), rec.branch, "wait-for-cpu", "just ci", "into the integration")
    assert all(tok in body for tok in toks)
    assert "into main" not in body
    assert "File any `decision` briefs before the final `info` gate brief." in body
    assert "commit: <full SHA>" in body
    assert f"division {rec.division}, even if the task names another" in body
    for ro_mode in ("investigate", "review"):
        ro_calls: list[list[str]] = []
        ro = dispatch_worker.dispatch_worker(
            dispatch_worker.DispatchOptions(str(repo), "Check logs", mode=ro_mode),
            runner=_herdr_stub([], ro_calls),
        )
        assert ro.error == ""
        ro_ws = next(c for c in ro_calls if c[:2] == ["workspace", "create"])
        assert ro_ws[ro_ws.index("--cwd") + 1] == str(repo)
    assert len(dispatch_worktree.load_worktrees(state)) == 1
    plain = tmp_path / "agent-practice-plain"
    plain.mkdir()
    p_calls: list[list[str]] = []
    p_res = dispatch_worker.dispatch_worker(
        dispatch_worker.DispatchOptions(str(plain), "No git", mode="build"),
        runner=_herdr_stub([], p_calls),
    )
    assert p_res.error == ""
    p_ws = next(c for c in p_calls if c[:2] == ["workspace", "create"])
    assert p_ws[p_ws.index("--cwd") + 1] == str(plain)


def test_civ_build_routes_by_subdirectory_and_isolates_containing_repo(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = _setup_env(tmp_path, monkeypatch)
    repo = tmp_path / "colony"
    _init_repo(repo)
    scope = repo / "docs/civ-globe"
    scope.mkdir(parents=True)
    _commit_file(repo, "docs/civ-globe/index.md", "# Civ\n", "Add Civ scope")
    config = tmp_path / "cfg/agent-ops/config.toml"
    with config.open("a", encoding="utf-8") as handle:
        _ = handle.write(
            f'\n[divisions.colony]\nshort = "col"\nrepos = [{json.dumps(str(repo))}]\n'
            f'\n[divisions.retvrn-to-civ]\nshort = "civ"\nparent = "colony"\n'
            f"repos = [{json.dumps(str(scope))}]\n"
        )
    (repo / "app.txt").write_text("owner WIP\n", encoding="utf-8")
    calls: list[list[str]] = []
    result = dispatch_worker.dispatch_worker(
        dispatch_worker.DispatchOptions(str(scope), "Edit Civ docs", kind="codex"),
        runner=_herdr_stub([], calls),
    )

    assert (result.error, result.division) == ("", "retvrn-to-civ")
    (record,) = dispatch_worktree.load_worktrees(state)
    tree = Path(record.worktree)
    assert (record.repo, record.division) == (str(repo), result.division)
    assert _git(tree, "rev-parse", "--show-toplevel") == str(tree)
    assert _git(tree, "branch", "--show-current") == record.branch
    assert (tree / "docs/civ-globe/index.md").is_file()
    assert (tree / "app.txt").read_text("utf-8") == "line1\nline2\n"
    assert (repo / "app.txt").read_text("utf-8") == "owner WIP\n"
    launch = next(call for call in calls if call[:2] == ["workspace", "create"])
    assert launch[launch.index("--cwd") + 1] == str(tree)
    assert launch[launch.index("--label") + 1] == "civ:ao"
    assert f"AGENT_OPS_WORKTREE={tree}" in launch

    calls.clear()
    read_only = dispatch_worker.dispatch_worker(
        dispatch_worker.DispatchOptions(
            str(scope), "Read Civ docs", mode="investigate", kind="codex"
        ),
        runner=_herdr_stub([], calls),
    )
    assert (read_only.error, read_only.division) == ("", "retvrn-to-civ")
    launch = next(call for call in calls if call[:2] == ["workspace", "create"])
    assert launch[launch.index("--cwd") + 1] == str(scope)
    assert dispatch_worktree.load_worktrees(state) == [record]


def test_clean_merge_and_deferrals(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = _setup_env(tmp_path, monkeypatch)
    repo = tmp_path / "agent-practice-clean"
    _init_repo(repo, "master")
    rec = dispatch_worktree.prepare_build_worktree(
        repo, "d-clean", "agent-practice", "ao-clean", state_dir=state
    )
    assert rec is not None
    wt = Path(rec.worktree)
    working = _herdr_stub([{"name": "ao-clean", "agent_status": "working"}])
    idle = _herdr_stub([{"name": "ao-clean", "agent_status": "done"}])
    assert (
        dispatch_worktree.integrate_completed(herdr=working, state_dir=state)[0].outcome
        == "pending"
    )
    assert (
        dispatch_worktree.integrate_completed(herdr=idle, state_dir=state)[0].outcome
        == "pending"
    )
    _ = (wt / "app.txt").write_text("line1\nline2\nfeature\n", encoding="utf-8")
    assert (
        dispatch_worktree.integrate_completed(herdr=idle, state_dir=state)[0].outcome
        == "deferred"
    )
    _commit_file(wt, "app.txt", "line1\nline2\nfeature\n", "add feature")
    _ = briefs.auto_brief_on_stop(
        {"AGENT_OPS_DISPATCH_ID": rec.dispatch_id, "AGENT_OPS_DIVISION": rec.division}
    )
    for blocked in (False, True):
        if blocked:
            blocker = _file_result(repo, rec.dispatch_id, "blocker")
        pending = dispatch_worktree.integrate_completed(herdr=idle, state_dir=state)
        assert [m.outcome for m in pending] == ["pending"]
        assert wt.is_dir()
    _ = _file_result(repo, rec.dispatch_id)
    _ = briefs.resolve_brief(blocker.id)
    _ = (repo / "app.txt").write_text("local edit\n", encoding="utf-8")
    assert (
        dispatch_worktree.integrate_completed(herdr=idle, state_dir=state)[0].outcome
        == "deferred"
    )
    _ = _git(repo, "checkout", "--", "app.txt")
    merged = dispatch_worktree.integrate_completed(herdr=idle, state_dir=state)
    assert [(m.outcome, m.division) for m in merged] == [("merged", "agent-practice")]
    assert not wt.exists()
    assert rec.branch not in _git(repo, "branch", "--list")
    assert "feature\n" in (repo / "app.txt").read_text("utf-8")
    assert _git(repo, "show", "master:app.txt").endswith("feature")
    assert dispatch_worktree.load_worktrees(state)[0].status == "merged"


@pytest.mark.parametrize(
    ("severities", "outcome", "held_by", "elsewhere"),
    [
        (("info", "decision"), "pending", "decision", None),
        (("decision", "info"), "pending", "decision", None),
        (("info", "blocker"), "pending", "blocker", None),
        (("decision",), "pending", "decision", None),
        ((), "merged", None, "info"),
        (("blocker",), "pending", "blocker", "info"),
        (("info gate: fail on Sprawl",), "pending", None, None),
        (("info gate blocked only on Sprawl decision",), "pending", None, None),
        (("info Gate: PASS, just ci green",), "merged", None, None),
    ],
)
def test_merge_uses_latest_gate_brief(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    severities: tuple[str, ...],
    outcome: str,
    held_by: str | None,
    elsewhere: briefs.Severity | None,
) -> None:
    state = _setup_env(tmp_path, monkeypatch)
    repo = tmp_path / "agent-practice-gate"
    _init_repo(repo)
    rec = dispatch_worktree.prepare_build_worktree(
        repo, "d-gate", "agent-practice", "ao-gate", state_dir=state
    )
    assert rec is not None
    wt = Path(rec.worktree)
    _commit_file(wt, "feature.txt", "feature\n", "add feature")
    for moment, entry in enumerate(severities, start=100):
        sev = next(known for known in briefs.SEVERITIES if entry.startswith(known))
        title = entry.removeprefix(sev).strip() or "gate: pass"
        _ = _file_result(repo, rec.dispatch_id, sev, now=moment, title=title)
    if elsewhere is not None:
        _ = _file_result(repo, rec.dispatch_id, elsewhere, now=200, division="sys")

    results = dispatch_worktree.integrate_completed(
        herdr=_herdr_stub([{"name": "ao-gate", "agent_status": "done"}]),
        state_dir=state,
    )

    assert [result.outcome for result in results] == [outcome]
    assert (repo / "feature.txt").exists() == (outcome == "merged")
    assert wt.exists() == (outcome == "pending")
    monkeypatch.setattr(cli_parallel, "integrate_completed", lambda: results)
    assert cli_parallel.cmd_tick_dispatches() == 0
    message = f"Dispatch {rec.dispatch_id}: waiting for worker gate brief (open {held_by} brief)"
    assert capsys.readouterr().out.startswith(message) == (held_by is not None)


@pytest.mark.parametrize(
    ("declaration", "target", "dev_history"),
    [
        ("", "master", "shared"),
        ("AGENTS.md", "master", "stale declaration"),
        ("agent-verify.toml", "release/stable", "shared"),
        ("", "master", "diverged"),
    ],
)
def test_merge_waits_for_integration_branch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    declaration: str,
    target: str,
    dev_history: str,
) -> None:
    state = _setup_env(tmp_path, monkeypatch)
    repo = tmp_path / "agent-practice-target"
    _init_repo(repo, target)
    if declaration:
        body = {
            "AGENTS.md": f"The integration branch is `{target}`.\n",
            "agent-verify.toml": f'base = "{target}"\n',
        }[declaration]
        _commit_file(repo, declaration, body, "declare target")
        _ = _git(repo, "branch", "main")
    base = _git(repo, "rev-parse", "HEAD")
    _ = _git(repo, "switch", "-c", "dev")
    if dev_history == "diverged":
        _commit_file(repo, "dev.txt", "dev only\n", "dev-only change")
    rec = _feature_worktree(repo, state, "d-target", "ao-target")
    wt = Path(rec.worktree)
    if dev_history == "stale declaration":
        _ = _git(repo, "merge", "--ff-only", rec.branch)
        _commit_file(
            repo,
            "AGENTS.md",
            "The integration branch is `dev`.\n",
            "stale dev declaration",
        )
    dev = _git(repo, "rev-parse", "dev")
    _file_result(repo, rec.dispatch_id)

    for _ in range(2):
        (result,) = dispatch_worktree.integrate_completed(
            herdr=_herdr_stub([]), state_dir=state
        )
        assert result.outcome == "deferred"
        assert result.brief_id
    (blocker,) = [
        b for b in briefs.list_briefs("agent-practice") if b.severity == "blocker"
    ]
    assert blocker.id == result.brief_id
    assert f"`{target}`" in blocker.summary
    assert "`dev`" in blocker.summary
    assert _git(repo, "branch", "--show-current") == "dev"
    assert _git(repo, "rev-parse", "dev") == dev
    assert _git(repo, "rev-parse", target) == base
    assert wt.is_dir()
    assert _git(repo, "rev-parse", rec.branch) == _git(wt, "rev-parse", "HEAD")

    _ = _git(repo, "switch", target)
    (retried,) = dispatch_worktree.integrate_completed(
        herdr=_herdr_stub([]), state_dir=state
    )
    assert _git(repo, "rev-parse", "dev") == dev
    if dev_history == "diverged":
        assert retried.outcome == "deferred"
        assert retried.brief_id
        assert _git(repo, "rev-parse", target) == base
        assert wt.is_dir()
    else:
        assert retried.outcome == "merged"
        assert _git(repo, "show", f"{target}:feature.txt") == "feature"
        assert not wt.exists()
        assert [brief.severity for brief in briefs.list_briefs("agent-practice")] == [
            "info"
        ]


def _fork_repo(
    tmp_path: Path, state: Path, *, landed: bool
) -> tuple[Path, dispatch_worktree.DispatchWorktree]:
    """Build a fork whose `master` tracks upstream and work lands on `local/integration`."""
    repo = tmp_path / "agent-practice-fork"
    _init_repo(repo, "master")
    _ = _git(repo, "switch", "-c", "local/integration")
    _commit_file(repo, "local.txt", "fork only\n", "fork-only change")
    rec = _feature_worktree(repo, state, "d-fork", "ao-fork")
    if landed:
        _ = _git(repo, "merge", "--ff-only", rec.branch)
        _ = _git(repo, "switch", "master")
    _file_result(repo, rec.dispatch_id)
    return repo, rec


@pytest.mark.parametrize("landed", [False, True])
def test_git_config_declares_fork_integration_branch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, landed: bool
) -> None:
    state = _setup_env(tmp_path, monkeypatch)
    repo, rec = _fork_repo(tmp_path, state, landed=landed)
    master = _git(repo, "rev-parse", "master")

    (unset,) = dispatch_worktree.integrate_completed(
        herdr=_herdr_stub([]), state_dir=state
    )
    assert unset.outcome == "deferred"
    assert unset.brief_id

    _ = _git(repo, "config", "agent-ops.integrationBranch", "local/integration")
    (result,) = dispatch_worktree.integrate_completed(
        herdr=_herdr_stub([]), state_dir=state
    )

    assert result.outcome == "merged"
    assert _git(repo, "show", "local/integration:feature.txt") == "feature"
    assert _git(repo, "rev-parse", "master") == master
    assert not Path(rec.worktree).exists()
    assert _git(repo, "branch", "--list", rec.branch) == ""
    assert [b.severity for b in briefs.list_briefs("agent-practice")] == ["info"]
    assert _git(repo, "branch", "--show-current") == (
        "master" if landed else "local/integration"
    )


def test_git_config_naming_missing_branch_defers_with_blocker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = _setup_env(tmp_path, monkeypatch)
    repo, rec = _fork_repo(tmp_path, state, landed=False)
    _ = _git(repo, "config", "agent-ops.integrationBranch", "local/missing")

    (result,) = dispatch_worktree.integrate_completed(
        herdr=_herdr_stub([]), state_dir=state
    )

    assert result.outcome == "deferred"
    (blocker,) = [
        b for b in briefs.list_briefs("agent-practice") if b.severity == "blocker"
    ]
    assert blocker.id == result.brief_id
    assert "agent-ops.integrationBranch" in blocker.summary
    assert "`local/missing`" in blocker.summary
    assert Path(rec.worktree).is_dir()


def test_merge_conflict_aborts_files_blocker_brief_and_surfaces_in_garden(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = _setup_env(tmp_path, monkeypatch)
    repo = tmp_path / "agent-practice-conflict"
    _init_repo(repo)
    rec = dispatch_worktree.prepare_build_worktree(
        repo, "d-conf", "agent-practice", "ao-conf", state_dir=state
    )
    assert rec is not None
    wt = Path(rec.worktree)
    _commit_file(wt, "app.txt", "worker change\nline2\n", "worker edit")
    _commit_file(repo, "app.txt", "main change\nline2\n", "main edit")
    _file_result(repo, rec.dispatch_id)

    res = dispatch_worktree.integrate_completed(herdr=_herdr_stub([]), state_dir=state)
    assert (res[0].outcome, res[0].conflict_files) == ("conflict", ("app.txt",))
    assert res[0].brief_id != ""
    assert _git(repo, "status", "--porcelain") == ""
    assert wt.is_dir()
    assert rec.branch in _git(repo, "branch", "--list")

    open_briefs = [
        b for b in briefs.list_briefs("agent-practice") if b.severity == "blocker"
    ]
    assert len(open_briefs) == 1
    assert (open_briefs[0].severity, open_briefs[0].id) == ("blocker", res[0].brief_id)
    assert (
        dispatch_worktree.integrate_completed(herdr=_herdr_stub([]), state_dir=state)
        == []
    )
    assert len(briefs.list_briefs("agent-practice")) == 2

    expected = f"dispatch-worktree: conflict in {repo.name} ({rec.branch}: app.txt)"
    assert dispatch_worktree.scan_conflicts(state) == [expected]

    def fake_exec(argv: Sequence[str], _cwd: Path | None) -> CommandResult:
        out = json.dumps({"result": {"agents": []}}) if argv[0] == "herdr" else ""
        return CommandResult(0, out, "")

    no_dir = tmp_path / "missing"
    digest = garden.run_garden(
        garden.GardenOptions(since="1h", repos=()),
        now=5000.0,
        events_path=no_dir,
        nightly_dir=no_dir,
        exec_fn=fake_exec,
    )
    assert any(expected in item for item in digest.findings)


def test_dirty_main_files_one_blocker_per_dispatch_and_reconciles_landed_tip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = _setup_env(tmp_path, monkeypatch)
    repo = tmp_path / "agent-practice-dirty"
    _init_repo(repo)
    records = []
    for worker in ("one", "two"):
        rec = _feature_worktree(
            repo, state, f"d-{worker}", f"ao-{worker}", f"{worker}.txt"
        )
        _file_result(repo, rec.dispatch_id)
        records.append(rec)
    _ = (repo / "app.txt").write_text("local edit\n", encoding="utf-8")

    for _ in range(2):
        results = dispatch_worktree.integrate_completed(
            herdr=_herdr_stub([]), state_dir=state
        )
        assert [result.detail for result in results] == ["main repo dirty"] * 2
    blockers = [
        b for b in briefs.list_briefs("agent-practice") if b.severity == "blocker"
    ]
    assert {b.run_id for b in blockers} == {"d-one", "d-two"}
    assert len(blockers) == 2
    assert all(b.repo == repo.name and str(repo) in b.summary for b in blockers)

    landed, unmerged = records
    _ = _git(repo, "merge", "--ff-only", landed.branch)
    _commit_file(repo, "later.txt", "later\n", "advance integration target")
    worker_notes = Path(landed.worktree) / "notes.txt"
    _ = worker_notes.write_text("keep\n", encoding="utf-8")
    head = _git(repo, "rev-parse", "HEAD")
    git = make_runner("git")

    def no_merge(args: Sequence[str]) -> CommandResult:
        assert args[2] != "merge"
        return git(args)

    results = dispatch_worktree.integrate_completed(
        herdr=_herdr_stub([]), git=no_merge, state_dir=state
    )
    assert {result.dispatch_id: result.outcome for result in results} == {
        landed.dispatch_id: "merged",
        unmerged.dispatch_id: "deferred",
    }
    assert _git(repo, "rev-parse", "HEAD") == head
    assert (repo / "app.txt").read_text("utf-8") == "local edit\n"
    assert worker_notes.read_text("utf-8") == "keep\n"
    assert Path(unmerged.worktree).exists()
    still_open = briefs.list_briefs("agent-practice", state_dir=state)
    assert {b.run_id for b in still_open if b.severity == "blocker"} == {"d-two"}


@pytest.mark.parametrize("mode", ["observe", "enforce"])
def test_tick_dispatches_verifies_tip_receipt_without_storing_hold(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    mode: str,
) -> None:
    state = _setup_env(tmp_path, monkeypatch)
    if mode == "enforce":
        with (tmp_path / "cfg/agent-ops/config.toml").open("a", encoding="utf-8") as fh:
            _ = fh.write('\n[receipts]\nmode = "enforce"\n')
    repo = tmp_path / "agent-practice-rcpt"
    _init_repo(repo, "master")
    base = _git(repo, "rev-parse", "HEAD")
    rec = dispatch_worktree.prepare_build_worktree(
        repo, "d-rcpt", "agent-practice", "ao-rcpt", state_dir=state
    )
    assert rec is not None
    _commit_file(Path(rec.worktree), "feature.txt", "v1\n", "worker commit")
    tip = _git(Path(rec.worktree), "rev-parse", "HEAD")
    _commit_file(repo, "other.txt", "adv\n", "master moved")
    _ = _file_result(repo, rec.dispatch_id)
    verifier = receipt_verifier(tmp_path, monkeypatch)
    log = verifier(1, "echo missing: sandbox-install receipt")
    (first,) = dispatch_worktree.integrate_completed(
        herdr=_herdr_stub([]), state_dir=state
    )
    assert (
        log.read_text("utf-8").splitlines()[-1]
        == f"verify --repo {repo} --sha {tip} --base {base}"
    )
    assert merge_holds.load_holds(state) == []
    if mode == "observe":
        assert first.outcome == "merged"
        assert (
            "warning: receipt-missing: missing: sandbox-install receipt"
            in capsys.readouterr().err
        )
        return
    assert (first.outcome, first.brief_id, first.detail) == (
        "pending",
        "receipt-missing",
        "receipt-missing: missing: sandbox-install receipt",
    )
    monkeypatch.setattr(cli_parallel, "integrate_completed", lambda: [first])
    assert cli_parallel.cmd_tick_dispatches() == 0
    assert (
        "receipt-missing: missing: sandbox-install receipt" in capsys.readouterr().out
    )
    _ = verifier(
        0,
        f"git -C {shlex.quote(rec.worktree)} commit --allow-empty -m unverified >/dev/null",
    )
    (second,) = dispatch_worktree.integrate_completed(
        herdr=_herdr_stub([]), state_dir=state
    )
    assert second.outcome == "merged"
    assert _git(repo, "rev-parse", "master^2") == tip
    assert merge_holds.load_holds(state) == []


def test_merge_refuses_a_gate_brief_that_does_not_name_the_tip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = _setup_env(tmp_path, monkeypatch)
    repo = tmp_path / "agent-practice-sha"
    _init_repo(repo, "master")
    rec = _feature_worktree(repo, state, "d-sha", "ao-sha")
    tip = _git(Path(rec.worktree), "rev-parse", "HEAD")
    herdr = _herdr_stub([{"name": "ao-sha", "agent_status": "done"}])

    def once(summary: str, now: float) -> str:
        _file_result(repo, rec.dispatch_id, summary=summary, bind=False, now=now)
        (result,) = dispatch_worktree.integrate_completed(herdr=herdr, state_dir=state)
        assert result.outcome == "pending"
        assert result.brief_id
        assert not (repo / "feature.txt").exists()
        return result.detail

    assert "records no commit SHA" in once("checks passed", 1)
    assert tip in once(f"commit: {'a' * 40}", 2)
    assert "records no commit SHA" in once(f"commit: {tip[:12]}", 3)
    _commit_file(Path(rec.worktree), "again.txt", "again\n", "second commit")
    moved = _git(Path(rec.worktree), "rev-parse", "HEAD")
    assert tip in once(f"commit: {tip}", 4)
    _file_result(
        repo, rec.dispatch_id, summary=f"commit: {moved.upper()}", bind=False, now=5
    )
    (merged,) = dispatch_worktree.integrate_completed(herdr=herdr, state_dir=state)
    assert merged.outcome == "merged"
    assert _git(repo, "rev-parse", "HEAD^2") == moved


def test_protected_config_diff_opens_a_lead_hold_until_released(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = _setup_env(tmp_path, monkeypatch)
    repo = tmp_path / "agent-practice-guard"
    _init_repo(repo, "master")
    rec = _feature_worktree(repo, state, "d-guard", "ao-guard", "app.txt")
    _commit_file(Path(rec.worktree), "justfile", "check:\n", "touch the justfile")
    _commit_file(
        Path(rec.worktree),
        "agent-verify.toml",
        'base = "master"\n',
        "touch agent-verify",
    )
    _file_result(repo, rec.dispatch_id)
    herdr = _herdr_stub([{"name": "ao-guard", "agent_status": "done"}])

    def tick() -> dispatch_worktree.IntegrateResult:
        (result,) = dispatch_worktree.integrate_completed(herdr=herdr, state_dir=state)
        return result

    held = tick()
    assert held.outcome == "pending"
    assert "protected-config" in held.detail
    assert "justfile" in held.detail
    assert "agent-verify.toml" in held.detail
    assert "app.txt" not in held.detail
    [hold] = merge_holds.load_holds(state)
    assert (hold.authority, hold.reason, hold.released, hold.id) == (
        "lead",
        "protected-config",
        None,
        held.brief_id,
    )
    assert tick().brief_id == hold.id
    assert len(merge_holds.load_holds(state)) == 1
    assert not (repo / "justfile").exists()
    released = merge_holds.release_hold(hold.id, {}, state_dir=state)
    assert not isinstance(released, str)
    assert released.released_by == "owner"
    merged = tick()
    assert merged.outcome == "merged"
    assert (repo / "justfile").is_file()
    assert (repo / "agent-verify.toml").is_file()


def test_resolved_blocker_does_not_hide_the_gate_pass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = _setup_env(tmp_path, monkeypatch)
    repo = tmp_path / "agent-practice-rank"
    _init_repo(repo, "master")
    rec = _feature_worktree(repo, state, "d-rank", "ao-rank")
    _file_result(repo, rec.dispatch_id, now=1)
    blocker = _file_result(
        repo,
        rec.dispatch_id,
        "blocker",
        now=2,
        title="stop",
        summary="wait",
        bind=False,
    )
    assert briefs.resolve_brief(blocker.id, now=3, state_dir=state) is not None
    herdr = _herdr_stub([{"name": "ao-rank", "agent_status": "done"}])
    (merged,) = dispatch_worktree.integrate_completed(herdr=herdr, state_dir=state)
    assert merged.outcome == "merged"
    assert (repo / "feature.txt").is_file()


def test_protected_hold_follows_the_diff_and_a_failed_list_writes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = _setup_env(tmp_path, monkeypatch)
    repo = tmp_path / "agent-practice-list"
    _init_repo(repo, "master")
    rec = _feature_worktree(repo, state, "d-list", "ao-list", "app.txt")
    _commit_file(Path(rec.worktree), "justfile", "check:\n", "touch the justfile")
    _file_result(repo, rec.dispatch_id, now=1)
    real = make_runner("git")
    deny = True

    def git(argv: Sequence[str]) -> CommandResult:
        if deny and "--name-only" in argv:
            return CommandResult(1, "", "diff failed")
        return real(argv)

    herdr = _herdr_stub([{"name": "ao-list", "agent_status": "done"}])

    def tick() -> dispatch_worktree.IntegrateResult:
        (result,) = dispatch_worktree.integrate_completed(
            herdr=herdr, git=git, state_dir=state
        )
        return result

    blocked = tick()
    assert blocked.outcome == "pending"
    assert blocked.detail == "could not list the diff"
    assert merge_holds.load_holds(state) == []
    deny = False
    held = tick()
    assert "justfile" in held.detail
    assert "agent-verify.toml" not in held.detail
    [hold] = merge_holds.load_holds(state)
    assert held.brief_id == hold.id
    _commit_file(
        Path(rec.worktree),
        "agent-verify.toml",
        'base = "master"\n',
        "touch agent-verify",
    )
    _file_result(
        repo,
        rec.dispatch_id,
        "decision",
        now=2,
        title="needs a look",
        summary="wait",
        bind=False,
    )
    pending = tick()
    assert pending.outcome == "pending"
    assert "decision" in pending.detail
    [again] = merge_holds.load_holds(state)
    assert (again.id, again.released, again.detail) == (
        hold.id,
        None,
        "agent-verify.toml, justfile",
    )
    deny = True
    stalled = tick()
    assert (stalled.outcome, stalled.brief_id) == ("pending", hold.id)
    [kept] = merge_holds.load_holds(state)
    assert kept.detail == again.detail
    assert not (repo / "justfile").exists()


def test_scan_conflicts_collapses_records_older_than_72h(tmp_path: Path) -> None:
    state, now = tmp_path / "state", 1_000_000.0
    cutoff = now - 72 * 3600
    assert dispatch_worktree.scan_conflicts(state, now=now) == []

    def add(
        did: str,
        repo: str,
        ts: float,
        status: dispatch_worktree.WorktreeStatus = "conflict",
    ) -> None:
        wt, br = f"{repo}/.worktrees/{did}", f"dispatch/{did}"
        rec = dispatch_worktree.DispatchWorktree(
            did, "ap", repo, wt, br, "abc", "ao-1", ts, status, ("app.txt",)
        )
        dispatch_worktree.upsert_record(rec, state)

    add("d-merged", "/r/old", cutoff - 10_000, "merged")
    assert dispatch_worktree.scan_conflicts(state, now=now) == []

    add("d-old-edge", "/r/alpha", cutoff - 1)
    add("d-oldest", "/r/beta", cutoff - 5000)
    add("d-old-same", "/r/alpha", cutoff - 100)
    summary = "dispatch-worktree: 3 conflict record(s) older than 3d in 2 repo(s), oldest d-oldest; see agent-ops cleanup"
    assert dispatch_worktree.scan_conflicts(state, now=now) == [summary]

    add("d-cutoff", "/r/alpha", cutoff)
    add("d-recent", "/r/gamma", now - 60)
    before = dispatch_worktree.load_worktrees(state)
    assert dispatch_worktree.scan_conflicts(state, now=now) == [
        "dispatch-worktree: conflict in alpha (dispatch/d-cutoff: app.txt)",
        "dispatch-worktree: conflict in gamma (dispatch/d-recent: app.txt)",
        summary,
    ]
    assert dispatch_worktree.load_worktrees(state) == before

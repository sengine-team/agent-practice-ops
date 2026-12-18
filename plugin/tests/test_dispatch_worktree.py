"""Tests for build-mode git worktree isolation, deterministic merge, and conflicts."""

from __future__ import annotations

import json
import re
import shlex
import subprocess
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from _prebrief_helpers import receipt_verifier
from agent_ops import (
    briefs,
    cli_parallel,
    dispatch_worker,
    dispatch_worktree,
    dispatch_worktree_store,
    garden,
    merge_holds,
)
from agent_ops.commands import CommandResult, Runner, make_runner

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


def _integrate(
    state: Path, herdr: Runner | None = None
) -> list[dispatch_worktree.IntegrateResult]:
    return dispatch_worktree.integrate_completed(
        herdr=_herdr_stub([]) if herdr is None else herdr, state_dir=state
    )


def _blockers(state: Path | None = None) -> list[briefs.Brief]:
    return [
        b
        for b in briefs.list_briefs("agent-practice", state_dir=state)
        if b.severity == "blocker"
    ]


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
        dispatch_worker.DispatchOptions(
            str(repo), "Brief division sys", scope="existing-module-fix"
        ),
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
        dispatch_worker.DispatchOptions(str(plain), "No git", scope="docs-only"),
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
        dispatch_worker.DispatchOptions(
            str(scope), "Edit Civ docs", kind="codex", design="docs/civ-globe/index.md"
        ),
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

    assert _integrate(state, working)[0].outcome == "pending"
    assert _integrate(state, idle)[0].outcome == "pending"
    _ = (wt / "app.txt").write_text("line1\nline2\nfeature\n", encoding="utf-8")
    assert _integrate(state, idle)[0].outcome == "deferred"
    _commit_file(wt, "app.txt", "line1\nline2\nfeature\n", "add feature")
    _ = briefs.auto_brief_on_stop(
        {"AGENT_OPS_DISPATCH_ID": rec.dispatch_id, "AGENT_OPS_DIVISION": rec.division}
    )
    for blocked in (False, True):
        if blocked:
            blocker = _file_result(repo, rec.dispatch_id, "blocker")
        assert [m.outcome for m in _integrate(state, idle)] == ["pending"]
        assert wt.is_dir()
    _ = _file_result(repo, rec.dispatch_id)
    _ = briefs.resolve_brief(blocker.id)
    _ = (repo / "app.txt").write_text("local edit\n", encoding="utf-8")
    assert _integrate(state, idle)[0].outcome == "deferred"
    _ = _git(repo, "checkout", "--", "app.txt")
    assert [(m.outcome, m.division) for m in _integrate(state, idle)] == [
        ("merged", "agent-practice")
    ]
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
    rec = _feature_worktree(repo, state, "d-gate", "ao-gate")
    wt = Path(rec.worktree)
    for moment, entry in enumerate(severities, start=100):
        sev = next(known for known in briefs.SEVERITIES if entry.startswith(known))
        title = entry.removeprefix(sev).strip() or "gate: pass"
        _ = _file_result(repo, rec.dispatch_id, sev, now=moment, title=title)
    if elsewhere is not None:
        _ = _file_result(repo, rec.dispatch_id, elsewhere, now=200, division="sys")

    results = _integrate(
        state, _herdr_stub([{"name": "ao-gate", "agent_status": "done"}])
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
        (result,) = _integrate(state)
        assert (result.outcome, bool(result.brief_id)) == ("deferred", True)
    (blocker,) = _blockers()
    assert blocker.id == result.brief_id
    assert (f"`{target}`" in blocker.summary, "`dev`" in blocker.summary) == (
        True,
        True,
    )
    assert _git(repo, "branch", "--show-current") == "dev"
    assert _git(repo, "rev-parse", "dev") == dev
    assert (_git(repo, "rev-parse", target), wt.is_dir()) == (base, True)
    assert _git(repo, "rev-parse", rec.branch) == _git(wt, "rev-parse", "HEAD")

    _ = _git(repo, "switch", target)
    (retried,) = _integrate(state)
    assert _git(repo, "rev-parse", "dev") == dev
    if dev_history == "diverged":
        assert (retried.outcome, bool(retried.brief_id)) == ("deferred", True)
        assert (_git(repo, "rev-parse", target), wt.is_dir()) == (base, True)
    else:
        assert (retried.outcome, wt.exists()) == ("merged", False)
        assert _git(repo, "show", f"{target}:feature.txt") == "feature"
        assert [b.severity for b in briefs.list_briefs("agent-practice")] == ["info"]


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

    (unset,) = _integrate(state)
    assert (unset.outcome, bool(unset.brief_id)) == ("deferred", True)

    _ = _git(repo, "config", "agent-ops.integrationBranch", "local/integration")
    (result,) = _integrate(state)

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

    (result,) = _integrate(state)
    assert result.outcome == "deferred"
    (blocker,) = _blockers()
    assert blocker.id == result.brief_id
    assert "agent-ops.integrationBranch" in blocker.summary
    assert ("`local/missing`" in blocker.summary, Path(rec.worktree).is_dir()) == (
        True,
        True,
    )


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

    res = _integrate(state)
    assert (res[0].outcome, res[0].conflict_files) == ("conflict", ("app.txt",))
    assert (bool(res[0].brief_id), _git(repo, "status", "--porcelain")) == (True, "")
    assert (wt.is_dir(), rec.branch in _git(repo, "branch", "--list")) == (True, True)
    open_briefs = _blockers()
    assert len(open_briefs) == 1
    assert (open_briefs[0].severity, open_briefs[0].id) == ("blocker", res[0].brief_id)
    assert (_integrate(state), len(briefs.list_briefs("agent-practice"))) == ([], 2)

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
        assert [r.detail for r in _integrate(state)] == ["main repo dirty"] * 2
    blockers = _blockers()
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
    assert {b.run_id for b in _blockers(state)} == {"d-two"}


def test_deferred_integration_replay_after_resolve(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = _setup_env(tmp_path, monkeypatch)
    repo = tmp_path / "agent-practice-deferred"
    _init_repo(repo)
    rec = _feature_worktree(repo, state, "d-deferred", "ao-deferred")
    _file_result(repo, rec.dispatch_id)
    _git(repo, "switch", "-c", "other")
    wakes: list[str] = []
    monkeypatch.setattr(
        "agent_ops.briefs.desk_hook.wake",
        lambda _desk, reason: wakes.append(reason) or "",
    )
    [first] = _integrate(state)
    assert first.outcome == "deferred"
    assert briefs.resolve_brief(first.brief_id, state_dir=state) is not None
    _git(repo, "switch", "-c", "another")
    for _ in range(10):
        [result] = _integrate(state)
        assert result == first
    assert len(wakes) == 1
    assert _blockers(state) == []
    found = briefs.list_briefs(rec.division, include_resolved=True, state_dir=state)
    assert [brief.id for brief in found if brief.severity == "blocker"] == [
        first.brief_id
    ]

    _git(repo, "switch", "main")
    _ = (repo / "app.txt").write_text("local edit\n", encoding="utf-8")
    [changed] = _integrate(state)
    assert changed.detail == "main repo dirty"
    assert changed.brief_id != first.brief_id
    assert len(wakes) == 2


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
    rec = _feature_worktree(repo, state, "d-rcpt", "ao-rcpt")
    tip = _git(Path(rec.worktree), "rev-parse", "HEAD")
    _commit_file(repo, "other.txt", "adv\n", "master moved")
    _ = _file_result(repo, rec.dispatch_id)
    verifier = receipt_verifier(tmp_path, monkeypatch)
    log = verifier(1, "echo missing: sandbox-install receipt")
    (first,) = _integrate(state)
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
    assert (first.outcome, first.brief_id) == ("pending", "receipt-missing")
    assert "missing: sandbox-install receipt" in first.detail
    monkeypatch.setattr(cli_parallel, "integrate_completed", lambda: [first])
    assert cli_parallel.cmd_tick_dispatches() == 0
    assert "missing: sandbox-install receipt" in capsys.readouterr().out
    _ = verifier(
        0,
        f"git -C {shlex.quote(rec.worktree)} commit --allow-empty -m unverified >/dev/null",
    )
    (second,) = _integrate(state)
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
        (result,) = _integrate(state, herdr)
        assert (result.outcome, bool(result.brief_id)) == ("pending", True)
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
    assert _integrate(state, herdr)[0].outcome == "merged"
    assert _git(repo, "rev-parse", "HEAD^2") == moved


def test_protected_config_diff_opens_a_lead_hold_until_released(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = _setup_env(tmp_path, monkeypatch)
    repo = tmp_path / "agent-practice-guard"
    _init_repo(repo, "master")
    rec = _feature_worktree(repo, state, "d-guard", "ao-guard", "app.txt")
    wt = Path(rec.worktree)
    _commit_file(wt, "justfile", "check:\n", "touch the justfile")
    _commit_file(wt, "agent-verify.toml", 'base = "master"\n', "touch agent-verify")
    _file_result(repo, rec.dispatch_id)
    herdr = _herdr_stub([{"name": "ao-guard", "agent_status": "done"}])

    def tick() -> dispatch_worktree.IntegrateResult:
        return _integrate(state, herdr)[0]

    held = tick()
    assert (held.outcome, "app.txt" in held.detail) == ("pending", False)
    tokens = ("protected-config", "justfile", "agent-verify.toml")
    assert all(tok in held.detail for tok in tokens)
    [hold] = merge_holds.load_holds(state)
    want = ("lead", "protected-config", None, held.brief_id)
    assert (hold.authority, hold.reason, hold.released, hold.id) == want
    assert (tick().brief_id, len(merge_holds.load_holds(state))) == (hold.id, 1)
    assert not (repo / "justfile").exists()
    released = merge_holds.release_hold(hold.id, {}, state_dir=state)
    assert not isinstance(released, str)
    assert released.released_by == "owner"
    assert tick().outcome == "merged"
    assert ((repo / "justfile").is_file(), (repo / "agent-verify.toml").is_file()) == (
        True,
        True,
    )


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
    assert _integrate(state, herdr)[0].outcome == "merged"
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
    _commit_file(Path(rec.worktree), "agent-verify.toml", 'base = "master"\n', "touch")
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
    assert (pending.outcome, "decision" in pending.detail) == ("pending", True)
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


def test_scan_conflicts_skips_resolved_briefs_and_removed_branches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state, now, cfile = (
        _setup_env(tmp_path, monkeypatch),
        1_000_000.0,
        "docs/context/current-state.md",
    )
    repo = tmp_path / "agent-practice-conflict"
    _init_repo(repo)

    def add_conflict(
        did: str, ts: float, bid: str
    ) -> dispatch_worktree.DispatchWorktree:
        rec = dispatch_worktree.prepare_build_worktree(
            repo, did, "agent-practice", f"ao-{did}", state_dir=state
        )
        assert rec is not None
        item = replace(
            rec, created_at=ts, status="conflict", conflict_files=(cfile,), brief_id=bid
        )
        dispatch_worktree.upsert_record(item, state)
        return item

    # Active open brief -> reported; resolving clears it.
    b_open = _file_result(repo, "d-open", "blocker", now=now - 120, bind=False)
    r_open = add_conflict("d-open", now - 120, b_open.id)
    assert dispatch_worktree.scan_conflicts(state, now=now) == [
        f"dispatch-worktree: conflict in {repo.name} ({r_open.branch}: {cfile})"
    ]
    assert briefs.resolve_brief(b_open.id, now=now - 60, state_dir=state) is not None
    assert dispatch_worktree.scan_conflicts(state, now=now) == []

    # Archived resolved briefs (recent + >72h old) are excluded even when branch remains.
    arch = state / "archive" / "briefs"
    arch.mkdir(parents=True, exist_ok=True)
    rows = [
        replace(b_open, id=f"b-{k}", run_id=k, created=ts, resolved=ts + 60)
        for k, ts in (("d-ar", now - 3600), ("d-ao", now - 96 * 3600))
    ]
    _ = (arch / "agent-practice.jsonl").write_text(
        "\n".join(json.dumps(b.to_dict()) for b in rows) + "\n", encoding="utf-8"
    )
    r_ar = add_conflict("d-ar", now - 3600, "b-d-ar")
    _ = _git(repo, "worktree", "remove", r_ar.worktree)
    _ = add_conflict("d-ao", now - 96 * 3600, "b-d-ao")
    assert dispatch_worktree.scan_conflicts(state, now=now) == []

    # Open brief: removed worktree keeps finding while branch exists; git errors fail closed; deleting branch clears it.
    b_man = _file_result(repo, "d-man", "blocker", now=now - 60, bind=False)
    r_man = add_conflict("d-man", now - 60, b_man.id)
    expected = f"dispatch-worktree: conflict in {repo.name} ({r_man.branch}: {cfile})"
    _ = _git(repo, "worktree", "remove", r_man.worktree)
    assert dispatch_worktree.scan_conflicts(state, now=now) == [expected]
    _ = _git(repo, "branch", "-D", r_man.branch)
    _ = _git(repo, "branch", f"{r_man.branch}/child")
    before = dispatch_worktree.load_worktrees(state)
    assert dispatch_worktree.scan_conflicts(
        state, now=now, git=lambda _argv: CommandResult(128, "", "fatal")
    ) == [expected]
    monkeypatch.setenv("AGENT_OPS_STATE_DIR", str(state))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "other-xdg"))
    assert dispatch_worktree.scan_conflicts(now=now) == []
    assert dispatch_worktree.load_worktrees(state) == before


def test_worktree_goal_round_trips_and_old_records_decode(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_OPS_STATE_DIR", str(tmp_path))
    old = {
        "dispatch_id": "d-old",
        "repo": "/r",
        "worktree": "/w",
        "branch": "b",
        "base_commit": "c",
        "created_at": 1.0,
    }
    (tmp_path / "dispatch-worktrees.json").write_text(json.dumps([old]))
    assert [w.goal for w in dispatch_worktree_store.load_worktrees(tmp_path)] == [""]
    goal = dispatch_worktree_store.goal_text("Implement h-1 panels. Then file a brief.")
    assert goal == "Implement h-1 panels."
    assert len(dispatch_worktree_store.goal_text("x" * 300)) == 120
    rec = dispatch_worktree_store.load_worktrees(tmp_path)[0]
    assert dispatch_worktree.record_goal(rec, "") is rec
    assert dispatch_worktree.record_goal(rec, "Implement h-1 panels. Then.")
    assert dispatch_worktree_store.load_worktrees(tmp_path)[0].goal == goal

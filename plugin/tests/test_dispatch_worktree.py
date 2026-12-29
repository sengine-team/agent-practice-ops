"""Exercise worktree isolation, deterministic merges and conflicts."""

from __future__ import annotations

import json
import time
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from _worktree_merge_helpers import (
    _blockers,
    _commit_file,
    _feature_worktree,
    _file_result,
    _git,
    _herdr_stub,
    _init_repo,
    _integrate,
    _setup_env,
)
from agent_ops import (
    briefs,
    dispatch_worker,
    dispatch_worktree,
    dispatch_worktree_churn,
    dispatch_worktree_run,
    dispatch_worktree_store,
    garden,
    merge_holds,
)
from agent_ops.commands import CommandResult, make_runner
from agent_ops.declare import Run
from agent_ops.integration import IntegrationError

if TYPE_CHECKING:
    from collections.abc import Sequence


def test_dispatch_worker_isolates_build_and_keeps_readonly_in_main(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = _setup_env(tmp_path, monkeypatch)
    monkeypatch.setenv("AGENT_OPS_DIVISION", "sys")
    repo = tmp_path / "agent-practice-demo"
    _init_repo(repo)

    def _agy_stub(target_calls: list[list[str]]) -> dispatch_worker.Runner:
        base_herdr = _herdr_stub([], target_calls)

        def run(args: Sequence[str]) -> CommandResult:
            if tuple(args[:2]) == ("agent", "read"):
                target_calls.append(list(args))
                return CommandResult(0, "───\n> \n───\n", "")
            if tuple(args[:2]) == ("agent", "get"):
                target_calls.append(list(args))
                body = json.dumps({"result": {"agent": {"agent_status": "working"}}})
                return CommandResult(0, body, "")
            return base_herdr(args)

        return run

    calls: list[list[str]] = []
    res = dispatch_worker.dispatch_worker(
        dispatch_worker.DispatchOptions(
            str(repo), "Brief division sys", scope="existing-module-fix"
        ),
        runner=_agy_stub(calls),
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
            runner=_agy_stub(ro_calls),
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
        runner=_agy_stub(p_calls),
    )
    assert p_res.error == ""
    p_ws = next(c for c in p_calls if c[:2] == ["workspace", "create"])
    assert p_ws[p_ws.index("--cwd") + 1] == str(plain)


def test_civ_build_routes_by_subdirectory_and_isolates_containing_repo(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = _setup_env(tmp_path, monkeypatch)
    repo = tmp_path / "demo-game"
    _init_repo(repo)
    scope = repo / "docs/civ-globe"
    scope.mkdir(parents=True)
    _commit_file(repo, "docs/civ-globe/index.md", "# Civ\n", "Add Civ scope")
    config = tmp_path / "cfg/agent-ops/config.toml"
    with config.open("a", encoding="utf-8") as handle:
        _ = handle.write(
            f'\n[divisions.demo-game]\nshort = "col"\nrepos = [{json.dumps(str(repo))}]\n'
            f'\n[divisions.demo-child]\nshort = "civ"\nparent = "demo-game"\n'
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

    assert (result.error, result.division) == ("", "demo-child")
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
    assert (read_only.error, read_only.division) == ("", "demo-child")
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


def test_sprawl_toml_merge_conflict_after_protected_hold_release(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = _setup_env(tmp_path, monkeypatch)
    repo = tmp_path / "agent-practice-sprawl-conflict"
    _init_repo(repo)
    _commit_file(
        repo, "agent-practice-sprawl.toml", "budget_lines = 1\n", "base sprawl"
    )
    rec = dispatch_worktree.prepare_build_worktree(
        repo, "d-sprawl", "agent-practice", "ao-sprawl", state_dir=state
    )
    assert rec is not None
    wt = Path(rec.worktree)
    _commit_file(
        wt, "agent-practice-sprawl.toml", "budget_lines = 2\n", "worker sprawl"
    )
    _commit_file(
        repo, "agent-practice-sprawl.toml", "budget_lines = 3\n", "main sprawl"
    )
    _file_result(repo, rec.dispatch_id)

    held = _integrate(state)[0]
    assert held.outcome == "pending"
    released = merge_holds.release_hold(held.brief_id, {}, state_dir=state)
    assert not isinstance(released, str)
    res = _integrate(state)
    assert (res[0].outcome, res[0].conflict_files) == (
        "conflict",
        ("agent-practice-sprawl.toml",),
    )
    assert _git(repo, "status", "--porcelain") == ""
    assert (repo / "agent-practice-sprawl.toml").read_text(encoding="utf-8") == (
        "budget_lines = 3\n"
    )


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
        "agent_ops.desk_hook.wake",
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


_PLAN = "docs/plans/2026-12-13-message-cli.md"


def _seed_conflict(repo: Path, state: Path, did: str, created: float) -> None:
    dispatch_worktree.upsert_record(
        dispatch_worktree.DispatchWorktree(
            did,
            "agent-practice",
            str(repo),
            str(repo / ".missing-worktree"),
            f"dispatch/{did}",
            "deadbeef",
            f"ao-{did}",
            created,
            "conflict",
            (_PLAN,),
        ),
        state_dir=state,
    )


def test_repeated_conflict_paths_ignore_old_and_self() -> None:
    now = 1_800_000_000.0
    repo = "/repos/agent-practice-ops"
    plan = _PLAN

    def row(
        did: str, created: float, path: str = plan
    ) -> dispatch_worktree.DispatchWorktree:
        return dispatch_worktree.DispatchWorktree(
            did,
            "ap",
            repo,
            repo,
            f"dispatch/{did}",
            "b",
            "ao",
            created,
            "conflict",
            (path,),
        )

    rows = (
        row("d-old", now - 8 * 86400),
        row("d-one", now - 3600),
        row("d-self", now - 10),
        row("d-two", now - 7200),
    )
    assert dispatch_worktree_churn.repeated_conflict_paths(
        rows, repo=repo, now=now, exclude="d-self"
    ) == {plan: 2}
    assert (
        dispatch_worktree_churn.repeated_conflict_paths(
            rows[:2], repo=repo, now=now, exclude="d-self"
        )
        == {}
    )


def test_repeated_plan_conflict_holds_the_next_merge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = _setup_env(tmp_path, monkeypatch)
    repo = tmp_path / "agent-practice-churn"
    _init_repo(repo, "master")
    (repo / "docs/plans").mkdir(parents=True)
    _commit_file(repo, _PLAN, "base\n", "plan")
    now = time.time()
    _seed_conflict(repo, state, "d-old", now - 8 * 86400)
    _seed_conflict(repo, state, "d-c1", now - 3600)
    once = dispatch_worktree.prepare_build_worktree(
        repo, "d-once", "agent-practice", "ao-once", state_dir=state
    )
    assert once is not None
    _commit_file(Path(once.worktree), _PLAN, "base\nonce\n", "one grant")
    _file_result(repo, once.dispatch_id)
    assert _integrate(state)[0].outcome == "merged"
    assert merge_holds.load_holds(state) == []

    _seed_conflict(repo, state, "d-c2", now - 1800)
    hot = dispatch_worktree.prepare_build_worktree(
        repo, "d-hot", "agent-practice", "ao-hot", state_dir=state
    )
    assert hot is not None
    _commit_file(Path(hot.worktree), _PLAN, "base\nonce\ngrant\n", "record grant")
    _file_result(repo, hot.dispatch_id)
    held = _integrate(state)[0]
    assert held.outcome == "pending"
    assert f"{_PLAN} (2 in 7d)" in held.detail
    assert "path-churn" in held.detail
    assert (repo / _PLAN).read_text(encoding="utf-8") == "base\nonce\n"
    released = merge_holds.release_hold(held.brief_id, {}, state_dir=state)
    assert not isinstance(released, str)
    assert _integrate(state)[0].outcome == "merged"
    assert (repo / _PLAN).read_text(encoding="utf-8") == "base\nonce\ngrant\n"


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


def test_one_bad_run_does_not_stop_the_others_registering(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    runs = [
        Run(ident, "work", 1.0, 200.0, 0.0, 1, units_repo=str(tmp_path))
        for ident in ("r-bad", "r-good")
    ]
    seen: list[str] = []

    def register(_repo: Path, run_id: str, _now: float) -> None:
        if run_id == "r-bad":
            raise IntegrationError("integration.json cannot be read")
        seen.append(run_id)

    monkeypatch.setattr(dispatch_worktree_run, "all_runs", lambda: runs)
    monkeypatch.setattr(dispatch_worktree_run, "register_completed_run", register)
    dispatch_worktree_run.register_ready_runs(100.0)
    dispatch_worktree_run.register_ready_runs(100.0)
    assert seen == ["r-good", "r-good"]
    assert "r-bad" in capsys.readouterr().err
    (brief,) = briefs.list_briefs("oversee")
    assert brief.severity == "blocker"
    assert "integration.json cannot be read" in brief.summary

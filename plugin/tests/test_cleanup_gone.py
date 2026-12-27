"""Records whose worktree was removed outside cleanup are closed only when safe."""

from __future__ import annotations

import json
import shutil
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from agent_ops import cleanup, host_config, paths
from agent_ops.commands import CommandResult, make_runner
from agent_ops.dispatch_worktree_store import (
    dispatch_lock,
    load_worktrees,
    upsert_record,
)
from cleanup_worktree_helpers import (
    commit_file,
    dw,
    fake_herdr,
    git,
    head_oid,
    init_repo,
    rec,
    sup_hold,
    sweep,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from agent_ops.dispatch_worktree_store import DispatchWorktree

NOW = 1_000_000.0


@pytest.fixture
def box(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path, str]:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    state = tmp_path / "state"
    state.mkdir()
    monkeypatch.setenv("AGENT_OPS_STATE_DIR", str(state))
    repo = tmp_path / "repo"
    return state, repo, init_repo(repo)


def _gone(
    repo: Path, did: str, base: str, *, ts: float = 10.0, conflict: bool = False
) -> DispatchWorktree:
    row = rec(did, repo, repo / ".worktrees" / f"dispatch-{did}", base, ts=ts)
    row = replace(row, status="conflict") if conflict else row
    upsert_record(row)
    return row


def _unlanded(repo: Path, did: str) -> None:
    tree = dw(repo, did)
    commit_file(tree, f"{did}.txt", did)
    shutil.rmtree(tree)


def _status(state: Path) -> dict[str, str]:
    return {r.dispatch_id: r.status for r in load_worktrees(state)}


def test_dry_run_lists_and_apply_closes(box: tuple[Path, Path, str]) -> None:
    state, repo, base = box
    _ = _gone(repo, "d-a", base)
    _ = _gone(repo, "d-c", base, conflict=True)
    upsert_record(replace(_gone(repo, "d-f", base), status="failed"))

    preview = sweep(state, repo, now=NOW, dry_run=True)
    assert preview.records_closed == ("d-a", "d-c")
    assert preview.to_dict()["records_closed"] == ["d-a", "d-c"]
    assert "records 2 closed" in preview.summary_line()
    assert _status(state) == {"d-a": "active", "d-c": "conflict", "d-f": "failed"}

    applied = sweep(state, repo, now=NOW)
    assert applied.records_closed == ("d-a", "d-c")
    assert _status(state) == {"d-a": "reaped", "d-c": "reaped", "d-f": "failed"}


def test_branch_must_be_landed(box: tuple[Path, Path, str]) -> None:
    state, repo, base = box
    _ = _gone(repo, "d-new", base)
    _unlanded(repo, "d-new")
    _ = _gone(repo, "d-old", base)
    _ = git(repo, "branch", "dispatch/d-old", base)

    result = sweep(state, repo, now=NOW)

    assert _status(state) == {"d-new": "active", "d-old": "reaped"}
    assert result.records_kept == ("d-new: branch has unlanded commits",)


@pytest.mark.parametrize("damage", ["moved", "not-git", "dangling-folder"])
def test_unavailable_repo_closes_nothing(
    box: tuple[Path, Path, str], tmp_path: Path, damage: str
) -> None:
    state, repo, base = box
    _ = _gone(repo, "d-a", base)
    if damage == "moved":
        _ = repo.rename(tmp_path / "elsewhere")
    elif damage == "not-git":
        shutil.rmtree(repo / ".git")
    else:
        (repo / ".worktrees").symlink_to(tmp_path / "unmounted")

    result = sweep(state, repo, now=NOW)

    assert (_status(state), result.records_closed) == ({"d-a": "active"}, ())
    assert result.records_kept[0].startswith("d-a: ")


@pytest.mark.parametrize(
    ("guard", "reason"),
    [
        ("young", "within grace period"),
        ("hold", "open merge hold"),
        ("pane", "live"),
        ("agent", "live"),
        ("run", "live"),
        ("cwd", "live"),
        ("remote-row", "remote return pending"),
        ("remote-launch", "remote return pending"),
        ("bad-launch", "launch record unreadable"),
        ("bad-returns", "merge hold or remote return state unreadable"),
        ("outside", "worktree outside the repo"),
    ],
)
def test_guarded_record_is_kept(
    box: tuple[Path, Path, str], tmp_path: Path, guard: str, reason: str
) -> None:
    state, repo, base = box
    row = _gone(
        repo, "d-a", base, ts=NOW - 60 if guard == "young" else 10.0, conflict=True
    )
    herdr = fake_herdr()
    launches = state / "dispatches"
    launches.mkdir()
    launch = {"dispatch_id": "d-a", "machine": "local", "pane": "w1:p1"}
    if guard == "hold":
        sup_hold(state, "d-a", "d-b", base, 20.0)
    elif guard == "pane":
        _ = (launches / "d-a.json").write_text(json.dumps(launch), encoding="utf-8")
        herdr = fake_herdr(panes=[{"pane_id": "w1:p1"}])
    elif guard == "agent":
        herdr = fake_herdr(agents=[{"name": row.agent}])
    elif guard == "run":
        (state / "runs" / "d-a").mkdir(parents=True)
    elif guard == "cwd":
        herdr = fake_herdr(panes=[{"cwd": f"{row.worktree} (deleted)"}])
    elif guard == "remote-row":
        returns = [{"dispatch_id": "d-a", "status": "active"}]
        _ = (state / "offload-returns.json").write_text(
            json.dumps(returns), encoding="utf-8"
        )
    elif guard == "remote-launch":
        _ = (launches / "d-a.json").write_text(
            json.dumps(launch | {"machine": "far"}), encoding="utf-8"
        )
    elif guard == "bad-launch":
        _ = (launches / "d-a.json").write_text("{", encoding="utf-8")
    elif guard == "bad-returns":
        _ = (state / "offload-returns.json").write_text("{", encoding="utf-8")
    elif guard == "outside":
        upsert_record(replace(row, worktree=str(tmp_path / "usb" / "tree")))

    result = sweep(state, repo, herdr=herdr, now=NOW)

    assert (_status(state), result.records_kept) == (
        {"d-a": "conflict"},
        (f"d-a: {reason}",),
    )


def test_one_ref_listing_per_repo_and_git_failure_keeps(
    box: tuple[Path, Path, str],
) -> None:
    state, repo, base = box
    for did in ("d-a", "d-b", "d-c"):
        _ = _gone(repo, did, base)
        _ = git(repo, "branch", f"dispatch/{did}", head_oid(repo))
    calls: list[Sequence[str]] = []
    real = make_runner("git")

    def failing(args: Sequence[str]) -> CommandResult:
        calls.append(args)
        if "for-each-ref" in args:
            return CommandResult(1, "", "broken")
        return real(args)

    result = cleanup.run_cleanup(
        cleanup.CleanupOptions(
            dry_run=False,
            apply=False,
            apply_worktrees=True,
            state_dir=state,
            host=host_config.HostConfig(),
            git=failing,
            herdr=fake_herdr(),
            now=NOW,
        )
    )

    assert result.records_closed == ()
    assert result.records_kept == tuple(
        f"{did}: git failed" for did in ("d-a", "d-b", "d-c")
    )
    listed = [
        c for c in calls if any(arg.startswith("--format=%(refname)%09") for arg in c)
    ]
    assert len(listed) == 1


def _sweep_with(
    state: Path, repo: Path, meanwhile: Callable[[], object], fired: list[bool]
) -> cleanup.CleanupResult:
    real = make_runner("git")

    def git_run(args: Sequence[str]) -> CommandResult:
        result = real(args)
        # The closing step's own ref listing: the first decision's last read.
        if any(arg.startswith("--format=%(refname)%09") for arg in args) and not fired:
            fired.append(True)
            _ = meanwhile()
        return result

    return cleanup.run_cleanup(
        cleanup.CleanupOptions(
            dry_run=False,
            apply=False,
            apply_worktrees=True,
            state_dir=state,
            host=host_config.HostConfig(projects=(repo,)),
            git=git_run,
            herdr=fake_herdr(),
            now=NOW,
        )
    )


@pytest.mark.parametrize("change", ["hold", "worktree", "commit"])
def test_change_between_decision_and_write_keeps_the_record(
    box: tuple[Path, Path, str], change: str
) -> None:
    state, repo, base = box
    row = _gone(repo, "d-a", base)
    changes: dict[str, Callable[[], object]] = {
        "hold": lambda: sup_hold(state, "d-a", "d-b", base, 20.0),
        "worktree": lambda: Path(row.worktree).mkdir(parents=True),
        "commit": lambda: _unlanded(repo, "d-a"),
    }

    fired: list[bool] = []

    result = _sweep_with(state, repo, changes[change], fired)

    assert (_status(state), result.records_closed) == ({"d-a": "active"}, ())
    assert fired


def test_busy_dispatch_lock_keeps_the_record(box: tuple[Path, Path, str]) -> None:
    state, repo, base = box
    _ = _gone(repo, "d-a", base)

    with dispatch_lock(repo, state):
        result = sweep(state, repo, now=NOW)

    assert _status(state) == {"d-a": "active"}
    assert result.records_kept == ("d-a: dispatch lock busy",)


def test_record_on_replaced_history_is_kept(box: tuple[Path, Path, str]) -> None:
    state, repo, base = box
    _ = _gone(repo, "d-old", "f" * 40)
    _ = _gone(repo, "d-new", base)

    result = sweep(state, repo, now=NOW)

    assert _status(state) == {"d-old": "active", "d-new": "reaped"}
    assert result.records_kept == ("d-old: history replaced",)


def test_moved_worktree_is_kept(box: tuple[Path, Path, str], tmp_path: Path) -> None:
    state, repo, base = box
    _ = _gone(repo, "d-a", base)
    tree = dw(repo, "d-a")
    _ = git(repo, "worktree", "move", str(tree), str(tmp_path / "moved"))
    _ = (tmp_path / "moved" / "draft.txt").write_text("x", encoding="utf-8")

    result = sweep(state, repo, now=NOW)

    assert _status(state) == {"d-a": "active"}
    assert result.records_kept == ("d-a: branch checked out elsewhere",)


@pytest.mark.parametrize(
    "ref",
    [
        "refs/remotes/origin/dispatch/d-a",
        "refs/archive/retired/d-a",
        "refs/archive/cleanup/dispatch/d-a/" + "0" * 40,
        "refs/archive/cleanup/retired/d-a/{tip}",
        "refs/offload/d-a",
        "refs/heads/rescue/d-a-wip",
    ],
)
def test_unlanded_work_under_another_ref_is_kept(
    box: tuple[Path, Path, str], ref: str
) -> None:
    state, repo, base = box
    _ = _gone(repo, "d-a", base)
    _ = _gone(repo, "d-b", base)
    tip = git(repo, "commit-tree", "HEAD^{tree}", "-p", base, "-m", "wip").strip()
    _ = git(repo, "update-ref", ref.format(tip=tip), tip)
    _ = git(repo, "update-ref", "refs/archive/retired/d-b", base)

    result = sweep(state, repo, now=NOW)

    assert _status(state) == {"d-a": "active", "d-b": "reaped"}
    assert result.records_kept == ("d-a: another ref has unlanded commits",)


def test_closing_logs_the_previous_statuses(box: tuple[Path, Path, str]) -> None:
    state, repo, base = box
    _ = _gone(repo, "d-a", base)
    _ = _gone(repo, "d-c", base, conflict=True)

    _ = sweep(state, repo, now=NOW, dry_run=True)
    assert not paths.events_file().exists()
    _ = sweep(state, repo, now=NOW)

    events = [
        json.loads(x)
        for x in paths.events_file().read_text(encoding="utf-8").split("\n")
        if x
    ]
    [closed] = [e for e in events if e["kind"] == "dispatch-records-closed"]
    assert closed["previous"] == {"d-a": "active", "d-c": "conflict"}


@pytest.mark.parametrize("ref", ["", "refs/heads/feature"])
def test_base_outside_the_integration_branch_is_kept(
    box: tuple[Path, Path, str], ref: str
) -> None:
    state, repo, base = box
    side = git(repo, "commit-tree", "HEAD^{tree}", "-p", base, "-m", "side").strip()
    if ref:
        _ = git(repo, "update-ref", ref, side)
    _ = _gone(repo, "d-side", side)
    _ = _gone(repo, "d-main", base)

    result = sweep(state, repo, now=NOW)

    assert _status(state) == {"d-side": "active", "d-main": "reaped"}
    assert result.records_kept == ("d-side: base not in integration branch",)

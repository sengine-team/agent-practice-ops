"""Commit-to-unit links survive rebase and retract without rewriting history."""

import json
import os
import subprocess
from pathlib import Path

import pytest
from agent_ops.cli import main
from agent_ops.verification_link_store import links_path, state_root
from agent_ops.verification_links import active_links, resolve_link

_DISPATCH = "d-20261220-1025-aaaa"
_UNIT = "v2"
_PLAN = "docs/plans/demo.md"


def _git(repo: Path, *args: str) -> str:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "test@example.invalid",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "test@example.invalid",
    }
    done = subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
        env=env,
    )
    return done.stdout.strip()


def _init_repo(repo: Path) -> None:
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "master")
    _git(repo, "config", "user.name", "Test")
    _git(repo, "config", "user.email", "test@example.invalid")
    (repo / "README").write_text("base\n", encoding="utf-8")
    _git(repo, "add", "README")
    _git(repo, "commit", "-q", "-m", "base")


def _commit_file(repo: Path, name: str, text: str, message: str) -> str:
    (repo / name).write_text(text, encoding="utf-8")
    _git(repo, "add", name)
    _git(repo, "commit", "-q", "-m", message)
    return _git(repo, "rev-parse", "HEAD")


def _write_merge_record(repo: Path, dispatch_id: str = _DISPATCH) -> None:
    path = state_root() / "dispatch-worktrees.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            [
                {
                    "dispatch_id": dispatch_id,
                    "division": "agent-practice",
                    "repo": str(repo.resolve()),
                    "worktree": str(repo / ".worktrees" / f"dispatch-{dispatch_id}"),
                    "branch": f"dispatch/{dispatch_id}",
                    "base_commit": "0" * 40,
                    "agent": "worker",
                    "created_at": 1.0,
                    "status": "merged",
                }
            ]
        ),
        encoding="utf-8",
    )


def _ledger_lines() -> list[str]:
    path = links_path()
    return path.read_text(encoding="utf-8").splitlines() if path.is_file() else []


def _add(
    repo: Path, commit: str, *, dispatch: str = _DISPATCH, unit: str = _UNIT
) -> int:
    return main(
        [
            "plan",
            "links",
            "add",
            "--repo",
            str(repo),
            "--commit",
            commit,
            "--plan",
            _PLAN,
            "--unit",
            unit,
            "--dispatch",
            dispatch,
            "--recorded-by",
            "tester",
        ]
    )


def test_add_records_patch_id_and_fields(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_repo(repo)
    sha = _commit_file(repo, "unit.txt", "work\n", "unit work")
    assert _add(repo, sha) == 0
    (link,) = active_links()
    assert link.commit == sha
    assert link.plan == _PLAN
    assert link.unit == _UNIT
    assert link.dispatch == _DISPATCH
    assert link.recorded_by == "tester"
    assert link.patch_id
    assert link.repo == str(repo.resolve())
    stored = json.loads(_ledger_lines()[0])
    assert stored["commit"] == sha
    assert stored["patch_id"] == link.patch_id


def test_add_accepts_several_commits_for_one_unit(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_repo(repo)
    first = _commit_file(repo, "a.txt", "a\n", "first")
    second = _commit_file(repo, "b.txt", "b\n", "second")
    assert (
        main(
            [
                "plan",
                "links",
                "add",
                "--repo",
                str(repo),
                "--commit",
                first,
                "--commit",
                second,
                "--plan",
                _PLAN,
                "--unit",
                _UNIT,
                "--dispatch",
                _DISPATCH,
            ]
        )
        == 0
    )
    commits = {link.commit for link in active_links()}
    assert commits == {first, second}


def test_retract_cancels_without_editing_earlier_lines(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_repo(repo)
    sha = _commit_file(repo, "unit.txt", "work\n", "unit work")
    assert _add(repo, sha) == 0
    before = _ledger_lines()
    (link,) = active_links()
    assert main(["plan", "links", "retract", link.id, "--recorded-by", "tester"]) == 0
    after = _ledger_lines()
    assert after[: len(before)] == before
    assert len(after) == len(before) + 1
    retracted = json.loads(after[-1])
    assert retracted["retracts"] == link.id
    assert active_links() == ()


def test_link_survives_rebase_by_patch_id_and_dispatch(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    _init_repo(repo)
    original = _commit_file(repo, "unit.txt", "work\n", "unit work")
    _write_merge_record(repo)
    assert _add(repo, original) == 0
    (link,) = active_links()
    parent = _git(repo, "rev-parse", f"{original}^")
    _git(repo, "checkout", "-q", parent)
    (repo / "README").write_text("rewritten\n", encoding="utf-8")
    _git(repo, "add", "README")
    _git(repo, "commit", "-q", "--amend", "-m", "base rewritten")
    _git(repo, "cherry-pick", original)
    rewritten = _git(repo, "rev-parse", "HEAD")
    _git(repo, "branch", "-f", "master", "HEAD")
    _git(repo, "checkout", "-q", "master")
    assert rewritten != original
    resolved = resolve_link(link, repo, "master")
    assert resolved.sha == rewritten
    assert resolved.stored == original
    assert resolved.reason == ""


def test_two_patch_id_candidates_leave_link_unresolved(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_repo(repo)
    original = _commit_file(repo, "unit.txt", "work\n", "unit work")
    _write_merge_record(repo)
    assert _add(repo, original) == 0
    (link,) = active_links()
    parent = _git(repo, "rev-parse", f"{original}^")
    _git(repo, "checkout", "-q", "--detach", parent)
    (repo / "README").write_text("rewritten\n", encoding="utf-8")
    _git(repo, "add", "README")
    _git(repo, "commit", "-q", "--amend", "-m", "base rewritten")
    _git(repo, "cherry-pick", original)
    _git(repo, "revert", "--no-edit", "HEAD")
    _git(repo, "cherry-pick", original)
    _git(repo, "branch", "-f", "master", "HEAD")
    assert original not in _git(repo, "rev-list", "master").splitlines()
    resolved = resolve_link(link, repo, "master")
    assert resolved.sha == ""
    assert "more than one" in resolved.reason


def test_failed_second_commit_writes_no_link(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_repo(repo)
    first = _commit_file(repo, "unit.txt", "work\n", "unit work")
    assert (
        main(
            [
                "plan",
                "links",
                "add",
                "--repo",
                str(repo),
                "--commit",
                first,
                "--commit",
                "deadbeef",
                "--plan",
                _PLAN,
                "--unit",
                _UNIT,
                "--dispatch",
                _DISPATCH,
            ]
        )
        == 2
    )
    assert _ledger_lines() == []
    assert active_links() == ()


def test_corrupt_ledger_line_fails_closed(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_repo(repo)
    sha = _commit_file(repo, "unit.txt", "work\n", "unit work")
    assert _add(repo, sha) == 0
    path = links_path()
    path.write_text(path.read_text(encoding="utf-8") + "{not-json\n", encoding="utf-8")
    with pytest.raises(ValueError, match="unreadable"):
        active_links()


def test_merge_commit_can_be_linked(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_repo(repo)
    _git(repo, "checkout", "-q", "-b", "work")
    _commit_file(repo, "unit.txt", "work\n", "unit work")
    _git(repo, "checkout", "-q", "master")
    _git(repo, "merge", "--no-ff", "--no-edit", "work")
    merge = _git(repo, "rev-parse", "HEAD")
    assert _add(repo, merge) == 0
    (link,) = active_links()
    assert link.commit == merge
    assert link.patch_id


def test_unmerged_dispatch_record_leaves_link_unresolved(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_repo(repo)
    original = _commit_file(repo, "unit.txt", "work\n", "unit work")
    _write_merge_record(repo)
    path = state_root() / "dispatch-worktrees.json"
    rows = json.loads(path.read_text(encoding="utf-8"))
    rows[0]["status"] = "active"
    path.write_text(json.dumps(rows), encoding="utf-8")
    assert _add(repo, original) == 0
    (link,) = active_links()
    parent = _git(repo, "rev-parse", f"{original}^")
    _git(repo, "checkout", "-q", parent)
    (repo / "README").write_text("rewritten\n", encoding="utf-8")
    _git(repo, "add", "README")
    _git(repo, "commit", "-q", "--amend", "-m", "base rewritten")
    _git(repo, "cherry-pick", original)
    _git(repo, "branch", "-f", "master", "HEAD")
    resolved = resolve_link(link, repo, "master")
    assert resolved.sha == ""
    assert "dispatch" in resolved.reason


def test_incomplete_ledger_object_fails_closed(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_repo(repo)
    sha = _commit_file(repo, "unit.txt", "work\n", "unit work")
    assert _add(repo, sha) == 0
    path = links_path()
    path.write_text(
        path.read_text(encoding="utf-8") + '{"retracts":"missing-id"}\n',
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="unreadable"):
        active_links()
    assert (
        main(
            [
                "plan",
                "links",
                "add",
                "--repo",
                str(repo),
                "--commit",
                sha,
                "--plan",
                _PLAN,
                "--unit",
                _UNIT,
                "--dispatch",
                _DISPATCH,
            ]
        )
        == 2
    )


def test_resolve_matches_dispatch_worktree_to_main_repo(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_repo(repo)
    original = _commit_file(repo, "unit.txt", "work\n", "unit work")
    _write_merge_record(repo)
    worktree = tmp_path / "wt"
    _git(repo, "worktree", "add", "-q", "--detach", str(worktree), "HEAD")
    assert _add(repo, original) == 0
    (link,) = active_links()
    parent = _git(repo, "rev-parse", f"{original}^")
    _git(repo, "checkout", "-q", parent)
    (repo / "README").write_text("rewritten\n", encoding="utf-8")
    _git(repo, "add", "README")
    _git(repo, "commit", "-q", "--amend", "-m", "base rewritten")
    _git(repo, "cherry-pick", original)
    rewritten = _git(repo, "rev-parse", "HEAD")
    _git(repo, "branch", "-f", "master", "HEAD")
    resolved = resolve_link(link, worktree, "master")
    assert resolved.sha == rewritten


def test_missing_dispatch_record_leaves_link_unresolved(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_repo(repo)
    original = _commit_file(repo, "unit.txt", "work\n", "unit work")
    assert _add(repo, original) == 0
    (link,) = active_links()
    parent = _git(repo, "rev-parse", f"{original}^")
    _git(repo, "checkout", "-q", parent)
    (repo / "README").write_text("rewritten\n", encoding="utf-8")
    _git(repo, "add", "README")
    _git(repo, "commit", "-q", "--amend", "-m", "base rewritten")
    _git(repo, "cherry-pick", original)
    _git(repo, "branch", "-f", "master", "HEAD")
    resolved = resolve_link(link, repo, "master")
    assert resolved.sha == ""
    assert "dispatch" in resolved.reason

"""Use local master changes and immutable object IDs to invalidate previews."""

from __future__ import annotations

import json
import subprocess
from typing import TYPE_CHECKING

import pytest
from agent_ops import brief_audit, brief_audit_git, brief_audit_store, briefs
from agent_ops.jsontypes import JsonObject

if TYPE_CHECKING:
    from pathlib import Path


def test_preview_cache_and_master_move(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    repo = tmp_path / "project"
    repo.mkdir()

    def git(*args: str) -> str:
        return subprocess.check_output(
            [
                "git",
                "-C",
                str(repo),
                "-c",
                "user.name=Test",
                "-c",
                "user.email=test@example.invalid",
                "-c",
                "commit.gpgSign=false",
                "-c",
                "core.hooksPath=/dev/null",
                *args,
            ],
            text=True,
        ).strip()

    _ = git("init", "-q", "-b", "master")
    root = tmp_path / "state"
    (root / "briefs").mkdir(parents=True)
    dispatches = []
    rows = []
    commits = []
    for idx in range(4):
        _ = git("commit", "--allow-empty", "-qm", str(idx))
        sha = git("rev-parse", "HEAD")
        commits.append(sha)
        dispatches.append(
            JsonObject(
                dispatch_id=f"d{idx}", division="books", repo=str(repo), status="merged"
            )
        )
        rows.append(
            briefs.Brief(
                f"b{idx}",
                "books",
                "gate: pass",
                f"commit: {sha}",
                "info",
                1,
                repo=str(repo),
                run_id=f"d{idx}",
            ).to_dict()
        )
    _ = (root / "dispatch-worktrees.json").write_text(json.dumps(dispatches))
    _ = (root / "briefs/books.json").write_text(json.dumps(rows))
    calls: list[str] = []
    orig = brief_audit_git._git

    def spy(repo: str, args: list[str], refs: list[str]) -> list[str]:
        calls.append(args[0])
        return orig(repo, args, refs)

    monkeypatch.setattr(brief_audit_git, "_git", spy)
    first = brief_audit.report(root, "books")
    assert first["eligible"] == ["b0", "b1", "b2", "b3"]
    assert calls == ["cat-file", "rev-list"]
    calls.clear()
    with monkeypatch.context() as m:
        m.setattr(
            brief_audit_store, "read", lambda _: pytest.fail("warm ledger reread")
        )
        assert json.dumps(
            brief_audit.report(root, "books"), sort_keys=True
        ) == json.dumps(first, sort_keys=True)
    assert calls == ["cat-file"]
    _ = git("update-ref", "refs/heads/master", commits[1])
    assert brief_audit.report(root, "books")["eligible"] == ["b0", "b1"]
    with pytest.raises(ValueError, match="changed"):
        _ = brief_audit_store.apply(root, "books", str(first["apply"]))
    _ = (root / "merge-holds.json").write_text('[{"key":"d1","released":null}]')
    assert brief_audit.report(root, "books")["eligible"] == ["b0"]
    cache = next((tmp_path / "cache").rglob("*.json"))
    _ = cache.write_text("{")
    assert brief_audit.report(root, "books")["eligible"] == ["b0"]
    monkeypatch.setattr(brief_audit_git, "_LIMIT", 0)
    proofs = {"a": JsonObject(repo=str(repo), commit=commits[-1])}
    brief_audit_git.verify(proofs)
    assert proofs["a"]["ancestry"] == "unknown ancestry"


def test_git_cache_reuses_definitive_off_master_results(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()

    def git(*args: str) -> str:
        return subprocess.check_output(
            [
                "git",
                "-C",
                str(repo),
                "-c",
                "user.name=Test",
                "-c",
                "user.email=test@example.invalid",
                "-c",
                "commit.gpgSign=false",
                *args,
            ],
            text=True,
        ).strip()

    _ = git("init", "-q", "-b", "master")
    _ = git("commit", "--allow-empty", "-qm", "base")
    _ = git("switch", "-qc", "worker")
    _ = git("commit", "--allow-empty", "-qm", "off-master")
    commit = git("rev-parse", "HEAD")
    proofs = {"receipt": JsonObject(repo=str(repo), commit=commit)}
    cache = JsonObject()
    brief_audit_git.verify(proofs, cache)
    assert proofs["receipt"]["ancestry"] == "off master"
    calls: list[str] = []
    original = brief_audit_git._git

    def tracked(repo_path: str, args: list[str], refs: list[str]) -> list[str]:
        calls.append(args[0])
        return original(repo_path, args, refs)

    monkeypatch.setattr(brief_audit_git, "_git", tracked)
    brief_audit_git.verify(proofs, cache)
    assert calls == ["cat-file"]

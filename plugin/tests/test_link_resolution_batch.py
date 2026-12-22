"""Batch plan-link resolution keeps Git and ledger reads bounded per receipt."""

from __future__ import annotations

import subprocess
from pathlib import Path

from agent_ops import verification_link_git, verification_patch, verification_verify
from agent_ops.verification_link_git import Resolved
from agent_ops.verification_link_store import Link


def _link(ident: str, patch: str, *, repo: str = "/repo", unit: str = "u") -> Link:
    return Link(
        ident, repo, f"stored-{ident}", patch, "docs/plan.md", unit, "d", "a", 1
    )


def test_batch_scans_rebased_target_once_and_groups_matching_patch_ids(
    tmp_path, monkeypatch
):
    from test_verification_links import _commit_file, _init_repo

    repo = tmp_path / "repo"
    _init_repo(repo)
    first = _commit_file(repo, "a", "first", "first")
    last = _commit_file(repo, "b", "second", "second")
    p = verification_link_git.patch_id(repo, first)
    q = verification_link_git.patch_id(repo, last)
    monkeypatch.setattr(
        verification_link_git, "_merged_dispatches", lambda _repo: frozenset({"d"})
    )
    original = verification_link_git._patch_candidates
    scans = []

    def observe(root, sha, wanted):
        scans.append((sha, wanted))
        return original(root, sha, wanted)

    monkeypatch.setattr(verification_link_git, "_patch_candidates", observe)
    links = (_link("one", p), _link("two", p), _link("three", q))
    rows = verification_link_git.resolve_links(links, repo, last)
    assert {key: row.sha for key, row in rows.items()} == {
        "one": first,
        "two": first,
        "three": last,
    }
    assert scans == [(last, {p, q})]


def test_batch_does_not_read_dispatch_ledger_for_direct_links(monkeypatch) -> None:
    calls: list[tuple[str, ...]] = []

    def git(_repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
        calls.append(args)
        return subprocess.CompletedProcess([], 0, "tip\n", "")

    monkeypatch.setattr(
        verification_patch,
        "run_git_command",
        git,
    )
    monkeypatch.setattr(
        verification_link_git.division_plan_git,
        "on_head",
        lambda _repo, _target, _commits: frozenset({"stored-one"}),
    )
    monkeypatch.setattr(
        verification_link_git,
        "_merged_dispatches",
        lambda _repo: (_ for _ in ()).throw(AssertionError("ledger read")),
    )
    result = verification_link_git.resolve_links(
        (_link("one", "p"),), Path("/repo"), "target"
    )
    assert result["one"] == Resolved("stored-one", "stored-one", "")
    assert calls == [("rev-parse", "--verify", "target^{commit}")]


def test_failed_target_never_claims_a_link_resolved(monkeypatch) -> None:
    monkeypatch.setattr(
        verification_patch,
        "run_git_command",
        lambda _repo, *_args: subprocess.CompletedProcess([], 1, "", ""),
    )
    monkeypatch.setattr(
        verification_link_git.division_plan_git,
        "on_head",
        lambda _repo, _target, _commits: frozenset(),
    )
    monkeypatch.setattr(
        verification_link_git, "_merged_dispatches", lambda _repo: frozenset({"d"})
    )
    result = verification_link_git.resolve_links(
        (_link("one", "p"),), Path("/repo"), "target"
    )
    assert result["one"].sha == ""
    assert "no commit matches" in result["one"].reason


def test_verification_scopes_once_and_reuses_resolution_for_each_unit(
    monkeypatch,
) -> None:
    same = _link("same", "p", unit="u1")
    foreign = _link("foreign", "q", repo="/foreign", unit="u2")
    calls: list[tuple[Link, ...]] = []
    monkeypatch.setattr(verification_verify, "active_links", lambda: (same, foreign))
    monkeypatch.setattr(
        verification_verify,
        "common_dir",
        lambda path: "/repo" if str(path) == "/repo" else "/foreign",
    )
    monkeypatch.setattr(
        verification_verify,
        "resolve_links",
        lambda links, _repo, _sha: (
            calls.append(tuple(links)) or {"same": Resolved("stored-same", "tip", "")}
        ),
    )
    evidence = verification_verify._links_by_unit(Path("/repo"), "docs/plan.md", "tip")
    assert calls == [(same,)]
    linked, rows = verification_verify._unit_links(evidence, "u1", "tip")
    assert linked
    assert rows[0]["resolved"] == "tip"
    assert verification_verify._unit_links(evidence, "u2", "tip") == (False, [])


def test_git_timeout_becomes_an_unresolved_result(monkeypatch) -> None:
    def timeout(*_args, **_kwargs):
        raise subprocess.TimeoutExpired("git", 10)

    monkeypatch.setattr(verification_link_git.subprocess, "run", timeout)
    result = verification_link_git.resolve_link(
        _link("one", "p"), Path("/repo"), "target"
    )
    assert result.sha == ""
    assert "unreadable target" in result.reason

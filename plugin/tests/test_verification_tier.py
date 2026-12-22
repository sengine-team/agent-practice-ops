"""Tests for diff tier classification, scoped recipes, verify CLI, and G3 parity."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
from agent_ops.verification_tier import PolicyError, classify_diff

REPO_ROOT = Path(__file__).resolve().parents[2]
POLICY_TOML = """\
version = 1
enabled = true

[docs]
allow = ["docs/**/*.md"]
exclude = ["docs/examples/**"]

[localized]
max_paths = 5
max_lines = 100
eligible_modules = ["agent_ops.summary"]

[recipes]
docs = ["just", "docs-scoped"]
localized_checks = ["just", "lint", "typecheck", "agent-practice-sprawl"]
localized_test_prefix = ["just", "test"]
full = ["just", "ci"]
"""

SPRAWL_TOML = """\
[[module]]
name = "agent_ops.summary"
paths = ["plugin/scripts/agent_ops/summary.py"]
tests = ["plugin/tests/test_summary.py"]
consumers = ["agent_ops.caller"]

[[module]]
name = "agent_ops.caller"
paths = ["plugin/scripts/agent_ops/caller.py"]
tests = ["plugin/tests/test_caller.py"]
consumers = []
"""


def _git(repo: Path, *args: str) -> str:
    res = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=True,
    )
    return res.stdout.strip()


def _commit(repo: Path, msg: str) -> str:
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", msg)
    return _git(repo, "rev-parse", "HEAD")


def _init_repo(tmp_path: Path, *, with_policy: bool = True) -> tuple[Path, str]:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "master")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test")
    if with_policy:
        (repo / "agent-ops-verification.toml").write_text(POLICY_TOML, encoding="utf-8")
    (repo / "agent-practice-sprawl.toml").write_text(SPRAWL_TOML, encoding="utf-8")
    (repo / "docs/plans").mkdir(parents=True)
    (repo / "docs/plans/p1.md").write_text("# Plan 1\n", encoding="utf-8")
    (repo / "plugin/scripts/agent_ops").mkdir(parents=True)
    (repo / "plugin/tests").mkdir(parents=True)
    (repo / "plugin/scripts/agent_ops/summary.py").write_text(
        "def public_api() -> str:\n"
        "    return _helper()\n\n"
        "def _helper() -> str:\n"
        "    return 'ok'\n",
        encoding="utf-8",
    )
    (repo / "plugin/scripts/agent_ops/caller.py").write_text(
        "from agent_ops.summary import public_api\n\n"
        "def run() -> str:\n"
        "    return public_api()\n",
        encoding="utf-8",
    )
    (repo / "plugin/tests/test_summary.py").write_text(
        "def test_s(): pass\n", encoding="utf-8"
    )
    (repo / "plugin/tests/test_caller.py").write_text(
        "def test_c(): pass\n", encoding="utf-8"
    )
    base = _commit(repo, "base")
    return repo, base


def test_docs_scoped_matches_just_docs() -> None:
    """G3: docs-scoped must invoke the exact same checker and config as just docs."""
    justfile = (REPO_ROOT / "justfile").read_text(encoding="utf-8")
    assert "docs:\n    agent-practice-docs check --strict" in justfile
    idx = justfile.index("docs-scoped *paths:")
    body = justfile[idx : idx + 600]
    assert "just docs" in body
    assert ".markdownlint-cli2.yaml" in body
    assert (REPO_ROOT / ".markdownlint-cli2.yaml").is_file()


def test_docs_only_tier_skips_pytest_and_smoke(tmp_path: Path) -> None:
    repo, base = _init_repo(tmp_path)
    (repo / "docs/plans/p1.md").write_text("# Plan 1\nUpdated.\n", encoding="utf-8")
    cand = _commit(repo, "doc update")
    dec = classify_diff(repo, base, cand)
    assert dec.tier == "docs"
    assert dec.commands == (("just", "docs-scoped", "docs/plans/p1.md"),)


def test_localized_internal_edit_and_docs(tmp_path: Path) -> None:
    repo, base = _init_repo(tmp_path)
    (repo / "plugin/scripts/agent_ops/summary.py").write_text(
        "def public_api() -> str:\n"
        "    return _helper()\n\n"
        "def _helper() -> str:\n"
        "    return 'updated'\n",
        encoding="utf-8",
    )
    (repo / "docs/plans/p1.md").write_text("# Plan 1\nNote.\n", encoding="utf-8")
    cand = _commit(repo, "internal helper + doc")
    dec = classify_diff(repo, base, cand)
    assert dec.tier == "localized"
    assert dec.selectors == (
        "plugin/tests/test_caller.py",
        "plugin/tests/test_summary.py",
    )
    assert dec.commands == (
        ("just", "lint", "typecheck", "agent-practice-sprawl"),
        ("just", "test", "plugin/tests/test_caller.py", "plugin/tests/test_summary.py"),
        ("just", "docs-scoped", "docs/plans/p1.md"),
    )


def test_test_only_change_is_localized(tmp_path: Path) -> None:
    repo, base = _init_repo(tmp_path)
    (repo / "plugin/tests/test_summary.py").write_text(
        "def test_s(): assert True\n", encoding="utf-8"
    )
    cand = _commit(repo, "test only")
    dec = classify_diff(repo, base, cand)
    assert dec.tier == "localized"


def test_imported_name_edit_forces_full(tmp_path: Path) -> None:
    repo, base = _init_repo(tmp_path)
    (repo / "plugin/scripts/agent_ops/summary.py").write_text(
        "def public_api() -> str:\n"
        "    return 'changed'\n\n"
        "def _helper() -> str:\n"
        "    return 'ok'\n",
        encoding="utf-8",
    )
    cand = _commit(repo, "edit imported name")
    dec = classify_diff(repo, base, cand)
    assert dec.tier == "full"
    assert dec.reason == "imported-name-changed"


def test_unmapped_policy_mode_and_thresholds_force_full(tmp_path: Path) -> None:
    repo, base = _init_repo(tmp_path)
    # Cross-module / ineligible module
    (repo / "plugin/scripts/agent_ops/caller.py").write_text(
        "from agent_ops.summary import public_api\n\ndef run() -> str:\n    return public_api() + '!'\n",
        encoding="utf-8",
    )
    c1 = _commit(repo, "ineligible")
    assert classify_diff(repo, base, c1).tier == "full"

    # Policy change
    _git(repo, "checkout", "-q", base)
    (repo / "agent-ops-verification.toml").write_text(
        POLICY_TOML + "\n", encoding="utf-8"
    )
    c2 = _commit(repo, "policy")
    assert classify_diff(repo, base, c2).reason == "policy-changed"

    # Executable mode change
    _git(repo, "checkout", "-q", base)
    target = repo / "plugin/scripts/agent_ops/summary.py"
    target.chmod(0o755)
    c3 = _commit(repo, "chmod")
    assert classify_diff(repo, base, c3).reason == "executable-mode"

    # Line threshold (> 100 lines)
    _git(repo, "checkout", "-q", base)
    (repo / "plugin/tests/test_summary.py").write_text(
        "\n".join(f"x_{i} = {i}" for i in range(110)) + "\n", encoding="utf-8"
    )
    c4 = _commit(repo, "too many lines")
    assert classify_diff(repo, base, c4).reason == "too-many-lines"


def test_missing_and_invalid_policy(tmp_path: Path) -> None:
    repo, base = _init_repo(tmp_path, with_policy=False)
    (repo / "docs/plans/p1.md").write_text("# Plan 1\nEdit.\n", encoding="utf-8")
    cand = _commit(repo, "doc edit")
    dec = classify_diff(repo, base, cand)
    assert dec.tier == "full"
    assert dec.reason == "no-policy"

    (repo / "agent-ops-verification.toml").write_text(
        "version = 99\n", encoding="utf-8"
    )
    bad = _commit(repo, "bad version")
    with pytest.raises(PolicyError):
        _ = classify_diff(repo, base, cand, target=bad)


def test_verify_cli_outputs_json(tmp_path: Path) -> None:
    repo, base = _init_repo(tmp_path)
    (repo / "docs/plans/p1.md").write_text("# Plan 1\nCLI.\n", encoding="utf-8")
    cand = _commit(repo, "cli doc")
    res = subprocess.run(
        [
            str(REPO_ROOT / "plugin/scripts/agent-ops"),
            "verify",
            "--repo",
            str(repo),
            "--base",
            base,
            "--candidate",
            cand,
            "--json",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, res.stderr
    data = json.loads(res.stdout)
    assert data["tier"] == "docs"
    assert data["commands"] == [["just", "docs-scoped", "docs/plans/p1.md"]]


def test_run_merge_evidence_pass_fail_and_holds(tmp_path: Path) -> None:
    from agent_ops.verification_evidence import (
        EvidenceRequest,
        load_evidence,
        run_merge_evidence,
    )

    state = tmp_path / "state"
    # Not enrolled
    (tmp_path / "no_pol").mkdir()
    repo_no, base_no = _init_repo(tmp_path / "no_pol", with_policy=False)
    (repo_no / "docs/plans/p1.md").write_text("# Edit\n", encoding="utf-8")
    cand_no = _commit(repo_no, "edit")
    out_no = run_merge_evidence(
        EvidenceRequest(
            repo=repo_no,
            base=base_no,
            target=base_no,
            candidate=cand_no,
            run_id="r1",
            state_dir=state,
        )
    )
    assert out_no.status == "not-enrolled"

    # Enrolled with passing docs command
    (tmp_path / "enrolled").mkdir()
    repo, _ = _init_repo(tmp_path / "enrolled")
    (repo / "agent-ops-verification.toml").write_text(
        POLICY_TOML.replace('docs = ["just", "docs-scoped"]', 'docs = ["true"]'),
        encoding="utf-8",
    )
    target = _commit(repo, "fast docs cmd")
    _git(repo, "checkout", "-b", "feat")
    (repo / "docs/plans/p1.md").write_text("# Plan 1\nPass.\n", encoding="utf-8")
    cand = _commit(repo, "doc pass")
    _git(repo, "checkout", "-q", "master")
    out = run_merge_evidence(
        EvidenceRequest(
            repo=repo,
            base=target,
            target=target,
            candidate=cand,
            run_id="r2",
            unit_id="u1",
            state_dir=state,
        )
    )
    assert out.status == "pass"
    assert "Tier: docs" in out.summary
    assert f"Merge: {out.merge_commit}" in out.summary
    assert f"Result: {out.result_id}" in out.summary
    recs = load_evidence(state)
    assert len(recs) == 1
    assert recs[0]["passed"] is True
    assert recs[0]["unit_id"] == "u1"

    # Unfamiliar schema version ignored by load_evidence
    ev_path = state / "verification" / "evidence.jsonl"
    with ev_path.open("a", encoding="utf-8") as fh:
        _ = fh.write(json.dumps({"schema_version": 999, "result_id": "bad"}) + "\n")
    assert len(load_evidence(state)) == 1

    # Failing command
    (repo / "agent-ops-verification.toml").write_text(
        POLICY_TOML.replace('docs = ["just", "docs-scoped"]', 'docs = ["false"]'),
        encoding="utf-8",
    )
    target_fail = _commit(repo, "fail docs cmd")
    out_fail = run_merge_evidence(
        EvidenceRequest(
            repo=repo,
            base=target,
            target=target_fail,
            candidate=cand,
            run_id="r3",
            state_dir=state,
        )
    )
    assert out_fail.status == "fail"

    # Invalid policy -> hold
    (repo / "agent-ops-verification.toml").write_text(
        "version = 99\n", encoding="utf-8"
    )
    target_bad = _commit(repo, "bad policy")
    out_bad = run_merge_evidence(
        EvidenceRequest(
            repo=repo,
            base=target,
            target=target_bad,
            candidate=cand,
            run_id="r4",
            state_dir=state,
        )
    )
    assert out_bad.status == "hold"

    # Conflict -> hold
    (tmp_path / "conflict").mkdir()
    repo_c, base_c = _init_repo(tmp_path / "conflict")
    _git(repo_c, "checkout", "-b", "branch-a")
    (repo_c / "docs/plans/p1.md").write_text("branch A\n", encoding="utf-8")
    cand_c = _commit(repo_c, "a")
    _git(repo_c, "checkout", "-q", "master")
    (repo_c / "docs/plans/p1.md").write_text("master B\n", encoding="utf-8")
    target_c = _commit(repo_c, "b")
    out_c = run_merge_evidence(
        EvidenceRequest(
            repo=repo_c,
            base=base_c,
            target=target_c,
            candidate=cand_c,
            run_id="r5",
            state_dir=state,
        )
    )
    assert out_c.status == "hold"
    assert "merge-preview-unavailable" in out_c.detail


def test_dispatch_worktree_merge_runs_scoped_evidence(tmp_path: Path) -> None:
    from agent_ops import briefs, dispatch_worktree_merge, dispatch_worktree_store

    state = tmp_path / "state"
    (tmp_path / "dw").mkdir()
    repo, _ = _init_repo(tmp_path / "dw")
    (repo / "agent-ops-verification.toml").write_text(
        POLICY_TOML.replace('docs = ["just", "docs-scoped"]', 'docs = ["false"]'),
        encoding="utf-8",
    )
    target_tip = _commit(repo, "fail docs cmd")
    wt = repo / ".worktrees/d-1"
    _git(repo, "worktree", "add", "-b", "dispatch/d-1", str(wt))
    (wt / "docs/plans/p1.md").write_text("# Plan 1\nEdit.\n", encoding="utf-8")
    tip = _commit(wt, "worker edit")
    rec = dispatch_worktree_store.DispatchWorktree(
        dispatch_id="d-1",
        division="agent-practice",
        repo=str(repo),
        worktree=str(wt),
        branch="dispatch/d-1",
        base_commit=target_tip,
        agent="p1",
        created_at=1.0,
    )
    _ = briefs.add_brief(
        briefs.BriefInput(
            "agent-practice",
            "gate: pass d-1",
            f"commit: {tip}",
            "info",
            repo.name,
            "d-1",
        ),
        state_dir=state,
    )
    res = dispatch_worktree_merge.integrate_dispatch(
        rec, state_dir=state, agent_statuses={"p1": "idle"}
    )
    assert res.outcome == "failed"
    assert "scoped verification failed" in res.detail
    all_briefs = briefs.list_briefs("agent-practice", state_dir=state)
    assert any(
        b.severity == "blocker" and b.title == "gate: fail d-1" for b in all_briefs
    )


def test_import_scan_skips_unrelated_sources(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agent_ops import verification_tier_ast as scan

    repo, _ = _init_repo(tmp_path)
    _ = (repo / "unrelated.py").write_text("answer = 42\n")
    base = _commit(repo, "unrelated source")
    path = repo / "plugin/scripts/agent_ops/summary.py"
    _ = path.write_text(path.read_text() + "\n# internal edit\n")
    tip = _commit(repo, "local edit")
    reads: list[str] = []
    read = scan.show_file

    def tracked(repo: Path, commit: str, rel: str) -> str | None:
        reads.append(rel)
        return read(repo, commit, rel)

    monkeypatch.setattr(scan, "show_file", tracked)
    assert classify_diff(repo, base, tip).tier == "localized"
    assert "unrelated.py" not in reads
    assert any(name.endswith("caller.py") for name in reads)

"""Tests for v5: --plan/--unit dispatch claims, provisional/landed links, and pre-merge gate."""

from __future__ import annotations

import argparse
import json
import subprocess
import time
from pathlib import Path

import pytest
from agent_ops import (
    briefs,
    dispatch_cli,
    dispatch_worker,
    dispatch_worktree,
    dispatch_worktree_merge,
    dispatch_worktree_plan,
    herdr_launch,
    merge_hold_gate,
    merge_holds,
    verification_gates,
    verification_links,
    verification_receipt,
    verification_verify,
)

_PLAN_TEXT = """# Demo plan

## Units

| id | title |
| --- | --- |
| u1 | Demo unit |

## Acceptance contract

```toml
[[unit]]
id = "u1"
title = "Demo unit"

[[unit.check]]
kind = "path"
path = "a.txt"

[[unit.check]]
kind = "path"
path = "b.txt"
```
"""


def _git(repo: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
    )
    return done.stdout.strip()


def _init_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "master")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test")
    plan = repo / "docs" / "plan.md"
    plan.parent.mkdir(parents=True)
    _ = plan.write_text(_PLAN_TEXT, encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "initial")
    return repo


def _setup_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, mode: str) -> Path:
    state = tmp_path / "state"
    cfg_dir = tmp_path / "config" / "agent-ops"
    cfg_dir.mkdir(parents=True)
    _ = (cfg_dir / "config.toml").write_text(
        f'mode = "observe"\n[rules]\nplan-unit = "{mode}"\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("XDG_STATE_HOME", str(state))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("AGENT_OPS_STATE_DIR", str(state / "agent-ops"))
    return state / "agent-ops"


def _make_dispatch(
    repo: Path,
    state_dir: Path,
    dispatch_id: str,
    files: tuple[str, ...],
    plan_links: tuple[tuple[str, str], ...],
) -> dispatch_worktree.DispatchWorktree:
    wt = dispatch_worktree.prepare_build_worktree(
        repo, dispatch_id, "practice", f"agent-{dispatch_id}", state_dir=state_dir
    )
    assert wt is not None
    wt = dispatch_worktree.record_goal(wt, "demo task", plan_links=plan_links)
    assert wt is not None
    wt_path = Path(wt.worktree)
    for name in files:
        _ = (wt_path / name).write_text("ok\n", encoding="utf-8")
    _git(wt_path, "add", ".")
    _git(wt_path, "commit", "-m", "work")
    tip = _git(wt_path, "rev-parse", "HEAD")
    _ = briefs.add_brief(
        briefs.BriefInput(
            "practice",
            f"gate: pass {dispatch_id}",
            f"done commit: {tip}",
            "info",
            repo.name,
            dispatch_id,
        ),
        state_dir=state_dir,
    )
    return wt


def test_dispatch_cli_parses_repeatable_plan_and_unit() -> None:
    parser = argparse.ArgumentParser()
    dispatch_cli.configure_dispatch_parser(parser, ("codex",))
    ns = parser.parse_args(
        [
            "repo",
            "task",
            "--scope",
            "docs-only",
            "--plan",
            "docs/plan.md",
            "--unit",
            "u1",
            "--unit",
            "u2",
        ]
    )
    opts = dispatch_worker.options_from_args(
        ns, lambda _r, _n, _o: herdr_launch.PermSpec("default", ())
    )
    assert opts.plan == ("docs/plan.md",)
    assert opts.unit == ("u1", "u2")
    assert dispatch_worktree.plan_link_pairs(opts.plan, opts.unit) == (
        ("docs/plan.md", "u1"),
        ("docs/plan.md", "u2"),
    )
    with pytest.raises(ValueError, match="together"):
        _ = verification_gates.parse_claims(("docs/plan.md",), ())


def test_passing_claim_is_shipped_at_gate_and_lands_link(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state_dir = _setup_env(monkeypatch, tmp_path, "enforce")
    repo = _init_repo(tmp_path)
    wt = _make_dispatch(
        repo, state_dir, "d-pass-1", ("a.txt", "b.txt"), (("docs/plan.md", "u1"),)
    )
    res = dispatch_worktree_merge.integrate_dispatch(
        wt, state_dir=state_dir, agent_statuses={}
    )
    assert res.outcome == "merged"
    receipts = verification_receipt.receipts_for(str(repo.resolve()), "docs/plan.md")
    assert len(receipts) == 1
    units = verification_receipt.rows_of(receipts[0].get("units"))
    assert units[0]["verdict"] == "shipped"
    links = verification_links.active_links()
    assert len(links) == 1
    assert links[0].plan == "docs/plan.md"
    assert links[0].unit == "u1"
    assert links[0].dispatch == "d-pass-1"
    assert links[0].commit == _git(repo, "rev-parse", "HEAD")


def test_partial_unit_observe_records_would_refuse_and_info_brief(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state_dir = _setup_env(monkeypatch, tmp_path, "observe")
    repo = _init_repo(tmp_path)
    wt = _make_dispatch(
        repo, state_dir, "d-obs-1", ("a.txt",), (("docs/plan.md", "u1"),)
    )
    res = dispatch_worktree_merge.integrate_dispatch(
        wt, state_dir=state_dir, agent_statuses={}
    )
    assert res.outcome == "merged"
    events_path = state_dir / "events.jsonl"
    events = [
        json.loads(line)
        for line in events_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert any(
        e.get("kind") == "plan-unit-would-refuse"
        or e.get("event") == "plan-unit-would-refuse"
        for e in events
    )
    obs_briefs = [
        b
        for b in briefs.list_briefs("practice", state_dir=state_dir)
        if b.title.startswith("plan-unit observe:")
    ]
    assert len(obs_briefs) == 1
    assert obs_briefs[0].severity == "info"
    assert "u1 (partial)" in obs_briefs[0].summary


def test_partial_unit_enforce_holds_with_plan_unit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state_dir = _setup_env(monkeypatch, tmp_path, "enforce")
    repo = _init_repo(tmp_path)
    wt = _make_dispatch(
        repo, state_dir, "d-enf-1", ("a.txt",), (("docs/plan.md", "u1"),)
    )
    res = dispatch_worktree_merge.integrate_dispatch(
        wt, state_dir=state_dir, agent_statuses={}
    )
    assert res.outcome == "pending"
    holds = merge_hold_gate.load_holds(state_dir)
    assert len(holds) == 1
    assert holds[0].reason == "plan-unit"
    assert holds[0].key == "d-enf-1"
    assert "u1 (partial)" in holds[0].detail
    assert "b.txt" in holds[0].detail
    assert "receipt v-" in holds[0].detail
    assert verification_links.active_links() == ()


def test_a_retiered_plan_unit_hold_still_holds_the_merge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state_dir = _setup_env(monkeypatch, tmp_path, "enforce")
    repo = _init_repo(tmp_path)
    wt = _make_dispatch(
        repo, state_dir, "d-enf-2", ("a.txt",), (("docs/plan.md", "u1"),)
    )
    _ = dispatch_worktree_merge.integrate_dispatch(
        wt, state_dir=state_dir, agent_statuses={}
    )
    [hold] = merge_hold_gate.load_holds(state_dir)
    monkeypatch.setenv("AGENT_OPS_STATE_DIR", str(state_dir))
    for key in merge_holds.OWNER_ONLY_ENVS:
        monkeypatch.delenv(key, raising=False)
    fixed = merge_holds.retier_hold(hold.id, "owner", "mistake", {"HOME": "x"})
    assert not isinstance(fixed, str)

    tip = _git(Path(wt.worktree), "rev-parse", "HEAD")

    res = dispatch_worktree_plan.plan_unit_refusal(wt, tip, state_dir)

    assert res is not None
    assert (res.outcome, res.brief_id) == ("pending", fixed.id)
    assert len(merge_hold_gate.load_holds(state_dir)) == 2


def test_dispatch_without_plan_links_is_untouched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state_dir = _setup_env(monkeypatch, tmp_path, "enforce")
    repo = _init_repo(tmp_path)
    wt = _make_dispatch(repo, state_dir, "d-none-1", ("c.txt",), ())
    res = dispatch_worktree_merge.integrate_dispatch(
        wt, state_dir=state_dir, agent_statuses={}
    )
    assert res.outcome == "merged"
    assert verification_receipt.receipts_for(str(repo.resolve()), "docs/plan.md") == []
    assert verification_links.active_links() == ()
    assert merge_hold_gate.load_holds(state_dir) == []
    assert time.time() > 0


def test_merged_dispatch_record_links_a_unit_without_a_ledger_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state_dir = _setup_env(monkeypatch, tmp_path, "observe")
    repo = _init_repo(tmp_path)
    plan = repo / "docs" / "plan.md"
    wt = _make_dispatch(
        repo, state_dir, "d-rec-1", ("a.txt", "b.txt"), (("docs/plan.md", "u1"),)
    )
    tip = _git(Path(wt.worktree), "rev-parse", "HEAD")
    _git(repo, "merge", "--no-ff", "-m", "land", wt.branch)

    def said() -> object:
        receipt = verification_verify.verify_sha(
            verification_verify.VerifyRequest(repo, plan, "HEAD")
        )
        [row] = verification_receipt.rows_of(receipt.get("units"))
        return row["verdict"]

    assert said() == "unlinked"  # The record is not merged yet.
    merge = _git(repo, "rev-parse", "HEAD")
    dispatch_worktree.finish_records("d-rec-1", "merged", state_dir, landed=merge)
    assert said() == "shipped"
    assert verification_links.active_links() == ()
    [link] = verification_links.add_links(
        verification_links.LinkDraft(
            repo, (tip,), "docs/plan.md", "u1", "d-rec-1", "lead"
        )
    )
    _ = verification_links.retract_link(link.id, "lead")
    assert said() == "regressed"  # A retraction also overrides the record.


def test_enforce_refuses_a_claim_it_cannot_verify(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ = _setup_env(monkeypatch, tmp_path, "enforce")
    repo = _init_repo(tmp_path)
    _ = (repo / "docs" / "bare.md").write_text("# No contract\n", encoding="utf-8")
    _ = (repo / "docs" / "bad.md").write_text(
        "## Acceptance contract\n\n```toml\nnot toml\n```\n", encoding="utf-8"
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "more plans")

    for plan, unit, reason in (
        ("docs/bad.md", "u1", "cannot verify docs/bad.md"),
        ("docs/gone.md", "u1", "cannot verify docs/gone.md"),
        ("docs/plan.md", "u9", "unknown unit"),
    ):
        claims = (verification_gates.PlanClaim(plan, (unit,)),)
        refused = verification_gates.pre_merge_gate(
            repo, "HEAD", claims, mode="enforce"
        )
        assert refused.verdict == "refuse"
        assert reason in refused.detail
        observed = verification_gates.pre_merge_gate(repo, "HEAD", claims)
        assert observed.verdict == "would-refuse"
    bare = (verification_gates.PlanClaim("docs/bare.md", ("u1",)),)
    passed = verification_gates.pre_merge_gate(repo, "HEAD", bare, mode="enforce")
    assert passed.verdict == "pass"  # Nothing declared, so nothing to prove.


def _record(state_dir: Path, repo: Path, base: str, **extra: str) -> None:
    row = {
        "dispatch_id": "d-x",
        "repo": str(repo),
        "branch": "dispatch/d-x",
        "base_commit": base,
        "status": "merged",
        "plan_links": [["docs/plan.md", "u1"]],
        **extra,
    }
    state_dir.mkdir(parents=True, exist_ok=True)
    _ = (state_dir / "dispatch-worktrees.json").write_text(
        json.dumps([row]), encoding="utf-8"
    )


def _evidence(state_dir: Path, candidate: str, target: str) -> None:
    row = {"run_id": "d-x", "passed": True, "candidate": candidate, "target": target}
    path = state_dir / "verification" / "evidence.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    _ = path.write_text(json.dumps(row) + "\n", encoding="utf-8")


def _advance(repo: Path, name: str) -> str:
    _ = (repo / name).write_text("x\n", encoding="utf-8")
    _git(repo, "add", name)
    _git(repo, "commit", "-m", name)
    return _git(repo, "rev-parse", "HEAD")


@pytest.mark.parametrize(
    "case",
    ["moved-branch", "outside-target", "in-base", "synced-master", "landed-outside"],
)
def test_merged_record_links_nothing_without_proven_work(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    state_dir = _setup_env(monkeypatch, tmp_path, "observe")
    repo = _init_repo(tmp_path)
    first = _git(repo, "rev-parse", "HEAD")
    base = _advance(repo, "base.txt")
    _git(repo, "checkout", "-b", "side")
    side = _advance(repo, "side.txt")
    _git(repo, "checkout", "master")
    newer = _advance(repo, "newer.txt")
    _git(repo, "branch", "dispatch/d-x", newer)
    _record(
        state_dir,
        repo,
        base,
        **({"landed_commit": side} if case == "landed-outside" else {}),
    )
    proof = {
        "outside-target": (side, base),
        "in-base": (base, first),
        "synced-master": (newer, newer),
    }
    if case in proof:
        _evidence(state_dir, *proof[case])

    assert verification_links.merged_record_links(repo, "docs/plan.md", "HEAD") == ()


def test_verified_candidate_links_after_the_branch_is_gone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state_dir = _setup_env(monkeypatch, tmp_path, "observe")
    repo = _init_repo(tmp_path)
    base = _git(repo, "rev-parse", "HEAD")
    work = _advance(repo, "work.txt")
    _record(state_dir, repo, base)
    _evidence(state_dir, work, base)

    [link] = verification_links.merged_record_links(repo, "docs/plan.md", "HEAD")

    assert (link.commit, link.unit, link.id) == (work, "u1", "record:d-x")
    _ = verification_links.retract_link("record:d-x", "lead")
    assert verification_links.merged_record_links(repo, "docs/plan.md", "HEAD") == ()
    for wrong in ("record:d-x", "record:d-none"):
        with pytest.raises(ValueError, match="unknown link"):
            _ = verification_links.retract_link(wrong, "lead")


def test_dispatch_with_no_work_of_its_own_gets_no_link(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state_dir = _setup_env(monkeypatch, tmp_path, "observe")
    repo = _init_repo(tmp_path)
    wt = _make_dispatch(
        repo, state_dir, "d-idle", ("x.txt",), (("docs/plan.md", "u1"),)
    )
    _ = _advance(repo, "other.txt")
    _git(Path(wt.worktree), "reset", "--hard", "master")
    _ = briefs.add_brief(
        briefs.BriefInput(
            "practice",
            "gate: pass d-idle",
            f"done commit: {_git(repo, 'rev-parse', 'HEAD')}",
            "info",
            repo.name,
            "d-idle",
        ),
        state_dir=state_dir,
    )

    res = dispatch_worktree_merge.integrate_dispatch(
        wt, state_dir=state_dir, agent_statuses={}
    )

    assert res.outcome == "merged"
    assert verification_links.active_links() == ()
    assert verification_links.merged_record_links(repo, "docs/plan.md", "HEAD") == ()

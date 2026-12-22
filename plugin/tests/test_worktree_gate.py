"""Check tip receipts, protected configuration and gate blockers."""

from __future__ import annotations

import shlex
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from _prebrief_helpers import receipt_verifier
from _worktree_merge_helpers import (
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
    cli_parallel,
    dispatch_worktree,
    merge_holds,
)
from agent_ops.commands import CommandResult, make_runner

if TYPE_CHECKING:
    from collections.abc import Sequence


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
    assert released.released_by == "agent-ops"
    assert tick().outcome == "merged"
    assert ((repo / "justfile").is_file(), (repo / "agent-verify.toml").is_file()) == (
        True,
        True,
    )


def test_a_retiered_protected_hold_still_holds_the_merge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = _setup_env(tmp_path, monkeypatch)
    repo = tmp_path / "agent-practice-retier"
    _init_repo(repo, "master")
    rec = _feature_worktree(repo, state, "d-guard", "ao-guard", "app.txt")
    _commit_file(Path(rec.worktree), "justfile", "check:\n", "touch the justfile")
    _file_result(repo, rec.dispatch_id)
    herdr = _herdr_stub([{"name": "ao-guard", "agent_status": "done"}])
    _ = _integrate(state, herdr)
    [hold] = merge_holds.load_holds(state)
    monkeypatch.setenv("AGENT_OPS_STATE_DIR", str(state))
    for key in merge_holds.OWNER_ONLY_ENVS:
        monkeypatch.delenv(key, raising=False)
    fixed = merge_holds.retier_hold(hold.id, "owner", "mistake", {"HOME": "x"})
    assert not isinstance(fixed, str)

    _commit_file(Path(rec.worktree), "agent-verify.toml", 'base = "m"\n', "more")
    _file_result(repo, rec.dispatch_id)

    (held,) = _integrate(state, herdr)

    assert (held.outcome, held.brief_id) == ("pending", fixed.id)
    assert "agent-verify.toml" in merge_holds.load_holds(state)[-1].detail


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

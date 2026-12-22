"""Tests for unit claims, lease contention, TTL takeovers, and unblocking."""

from __future__ import annotations

import json
import os
import sys
from typing import TYPE_CHECKING

import pytest
from _claims_helpers import (
    GIT,
    HOOK,
    NOW,
    SCRIPTS,
    SKELETON_PLAN,
    TTL,
    Setup,
    entries,
    events,
    head,
    isolate_claims_state,
    make_run,
    payload,
    reason,
    send,
    shell,
    start_together,
    status_of,
    take,
    tree_with_commit,
    worktree,
    write,
)
from agent_ops import claims, cli, integration, ledger, units
from agent_ops.commands import CommandResult
from agent_ops.runs import bind_session, locked_run

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path


@pytest.fixture(autouse=True)
def state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    return isolate_claims_state(tmp_path, monkeypatch)


# ---------------------------------------------------------- exclusive claims


def test_exclusive_create_one_winner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two worker sessions claim unit a in the same second: one wins, and
    the other is denied with the reason for its assigned unit."""
    setup = make_run(tmp_path, monkeypatch)
    trees = [worktree(setup, "a"), worktree(setup, "a-twin")]
    env = {
        **os.environ,
        "AGENT_RUNS_HOOK_HOST": "claude",
        "AGENT_RUNS_RUN_ID": setup.run,
        "AGENT_RUNS_UNIT": "a",
    }
    inputs = [
        json.dumps(
            payload(
                "PreToolUse",
                tree,
                f"worker-{index}",
                tool="Write",
                tool_input={"file_path": str(tree / "src/core/x.py"), "content": "x"},
            )
        )
        for index, tree in enumerate(trees)
    ]
    command = [sys.executable, str(HOOK), "PreToolUse"]
    replies = start_together([command, command], inputs, env)
    assert sorted(bool(reply) for reply in replies) == [False, True]
    text = reason(next(reply for reply in replies if reply))
    assert "unit a cannot be claimed" in text
    assert "another session holds it" in text
    assert "Try unit" not in text
    assert len(entries(setup, "claim")) == 1
    assert status_of(setup, "a") == "claimed"
    assert not events("hook-error")


def test_stop_hook_does_not_renew_unit_claim(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    tree = worktree(setup, "a")
    first = take(setup, "a", "s1", NOW, tree=str(tree))
    assert isinstance(first, claims.Claim)
    moment = NOW + claims.RENEW_SECONDS

    _ = send(setup, "Stop", tree, "s1", at=moment)
    assert claims.held_by(setup.repo, setup.run, "s1") == first

    _ = send(setup, "PreToolUse", tree, "s1", at=moment + 1, tool="Read")
    latest = claims.held_by(setup.repo, setup.run, "s1")
    assert latest is not None
    assert latest.renewed == moment + 1


def test_tick_preserves_claim_renewed_during_inactive_inventory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    first = take(setup, "a", "s1", NOW, tree=str(worktree(setup, "a")))
    assert isinstance(first, claims.Claim)
    moment = NOW + claims.RENEW_SECONDS

    def herdr(args: Sequence[str]) -> CommandResult:
        assert list(args) == ["agent", "list"]
        assert claims.renew(setup.repo, setup.run, "a", "s1", moment)
        row = {"foreground_cwd": first.worktree, "agent_status": "done"}
        return CommandResult(0, json.dumps({"result": {"agents": [row]}}), "")

    active = claims.tick_claim_units(
        claims.TickClaims(setup.repo, setup.run, moment, {"a"}, dry_run=False), herdr
    )
    assert active == {"a"}
    latest = claims.held_by(setup.repo, setup.run, "s1")
    assert latest is not None
    assert latest.renewed == moment
    assert status_of(setup, "a") == "claimed"


def test_takeover_after_ttl_logged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    first = take(setup, "a", "s1", NOW)
    assert isinstance(first, claims.Claim)
    assert first.ttl_s == TTL
    assert (setup.folder / "claims" / "a.json").is_file()
    assert take(setup, "a", "s2", NOW + TTL) == "taken"  # not yet expired
    assert not claims.expired(first, NOW + TTL)
    assert claims.expired(first, NOW + TTL + 1)
    second = take(setup, "a", "s2", NOW + TTL + 1)
    assert isinstance(second, claims.Claim)
    assert second.holder == "s2"
    taken = entries(setup, "takeover")
    assert len(taken) == 1
    assert taken[0].fields["unit"] == "a"
    assert taken[0].fields["previous"] == "s1"
    assert taken[0].fields["holder"] == "s2"
    assert not claims.renew(setup.repo, setup.run, "a", "s1", NOW + TTL + 2)
    assert not claims.release(setup.repo, setup.run, "a", "s1", NOW + TTL + 2)
    assert status_of(setup, "a") == "claimed"
    leftovers = sorted(p.name for p in (setup.folder / "claims").iterdir())
    assert leftovers == ["a.json"]


def test_two_processes_claim_a_fresh_unit_one_wins(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The claim race itself, with no hook and no run lock around it: two
    processes call claims.claim for the same free unit at once. The claims
    flock and the O_EXCL create let exactly one win; the other is told
    the unit is taken, and another unit is still free to try."""
    setup = make_run(tmp_path, monkeypatch)
    script = (
        "import sys\n"
        f"sys.path.insert(0, {str(SCRIPTS)!r})\n"
        "from pathlib import Path\n"
        "from agent_ops import claims\n"
        "holder = sys.stdin.read().strip()\n"
        "got = claims.claim(Path(sys.argv[1]), sys.argv[2], 'b', holder,\n"
        "    '/wt/' + holder, 'run/x/b', float(sys.argv[3]), base='0' * 40)\n"
        "print(got if isinstance(got, str) else 'won:' + got.holder)\n"
    )
    command = [sys.executable, "-c", script, str(setup.repo), setup.run, str(NOW)]
    for _ in range(3):  # the race is real, so run it a few times
        claims_dir = setup.folder / "claims"
        for leftover in claims_dir.glob("*.json") if claims_dir.is_dir() else []:
            leftover.unlink()
        _ = units.set_status(setup.repo, setup.run, "b", "todo")
        results = start_together([command] * 2, ["p1\n", "p2\n"], {**os.environ})
        winners = [r for r in results if r.startswith("won:")]
        assert len(winners) == 1, results
        assert [r for r in results if not r.startswith("won:")] == ["taken"]
        assert claims.holder_of(setup.repo, setup.run, "b") == winners[0][4:]
    assert "b" not in claims.next_claimable(setup.repo, setup.run, NOW)
    assert claims.next_claimable(setup.repo, setup.run, NOW)[0] == "a"


def test_three_takers_one_wins(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    setup = make_run(tmp_path, monkeypatch)
    assert isinstance(take(setup, "a", "old", NOW), claims.Claim)
    script = (
        "import sys\n"
        f"sys.path.insert(0, {str(SCRIPTS)!r})\n"
        "from pathlib import Path\n"
        "from agent_ops import claims\n"
        "holder = sys.stdin.read().strip()\n"
        "got = claims.claim(Path(sys.argv[1]), sys.argv[2], 'a', holder,\n"
        "    '/wt/' + holder, 'run/x/a', float(sys.argv[3]), base='0' * 40)\n"
        "print(got if isinstance(got, str) else 'won:' + got.holder)\n"
    )
    command = [
        sys.executable,
        "-c",
        script,
        str(setup.repo),
        setup.run,
        str(NOW + TTL + 100),
    ]
    results = start_together([command] * 3, ["t1\n", "t2\n", "t3\n"], {**os.environ})
    winners = [r for r in results if r.startswith("won:")]
    assert len(winners) == 1, results
    assert sorted(r for r in results if not r.startswith("won:")) == ["taken", "taken"]
    taken = entries(setup, "takeover")
    assert len(taken) == 1
    assert f"won:{taken[0].fields['holder']}" == winners[0]
    held = claims.held_by(setup.repo, setup.run, winners[0].removeprefix("won:"))
    assert held is not None
    assert held.unit == "a"


# ---------------------------------------------------------------- the cap


def test_workers_cap(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    setup = make_run(tmp_path, monkeypatch)
    for index, unit in enumerate("abcd"):
        assert isinstance(take(setup, unit, f"s{index}", NOW), claims.Claim)
    assert take(setup, "e", "s4", NOW) == "workers"
    assert claims.next_claimable(setup.repo, setup.run, NOW) == []
    tree = worktree(setup, "e")
    text = reason(write(setup, tree, "s4", tree / "src/x.py", at=NOW, unit="e"))
    assert "most a run allows" in text
    assert "agent-ops claim " not in text
    assert claims.release(setup.repo, setup.run, "a", "s0", NOW)
    assert claims.next_claimable(setup.repo, setup.run, NOW, worktree=str(tree)) == [
        "e"
    ]
    assert status_of(setup, "a") == "todo"
    assert isinstance(take(setup, "e", "s4", NOW), claims.Claim)
    assert take(setup, "a", "s5", NOW) == "workers"
    # An expired claim no longer counts toward the cap.
    assert isinstance(take(setup, "a", "s5", NOW + TTL + 1), claims.Claim)


def test_claim_refusals(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    setup = make_run(tmp_path, monkeypatch)
    assert take(setup, "f", "s1", NOW) == "deps"
    assert take(setup, "zz", "s1", NOW) == "unknown"
    assert isinstance(take(setup, "b", "s1", NOW, tree="/wt/one"), claims.Claim)
    assert take(setup, "c", "s2", NOW, tree="/wt/one") == "worktree"
    again = take(setup, "b", "s1", NOW + 5, tree="/wt/one")
    assert isinstance(again, claims.Claim)  # the holder may claim again
    assert len(entries(setup, "claim")) == 1


def test_skeleton_blocks_other_claims(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch, plan=SKELETON_PLAN)
    assert take(setup, "b", "s1", NOW) == "skeleton"
    assert claims.next_claimable(setup.repo, setup.run, NOW) == ["s"]


def finish(setup: Setup, unit: str) -> None:
    """What `agent-ops units done` leaves: a record and the done status."""
    approval = units.load_approval(setup.run)
    assert approval is not None
    row = next(u for u in approval.units.units if u.id == unit)
    units.record_done(setup.run, unit, row.check, NOW)
    assert units.set_status(setup.repo, setup.run, unit, "done")


def merged_entry(setup: Setup, unit: str, commit: str) -> None:
    ledger.append(setup.folder, ledger.MERGED, NOW, unit=unit, commit=commit)


def test_a_dependency_counts_only_once_merged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Done is not enough: f's branch starts at the integration tip, so a's
    code must be merged there before f can be claimed."""
    setup = make_run(tmp_path, monkeypatch)
    assert isinstance(take(setup, "a", "s1", NOW), claims.Claim)
    finish(setup, "a")
    assert take(setup, "f", "s2", NOW) == "deps"
    assert claims.why_not(setup.repo, setup.run, "f", NOW) == "deps"
    assert "f" not in claims.next_claimable(setup.repo, setup.run, NOW)
    text = claims.refusal_text(setup.run, "f", "deps")
    assert "merged" in text
    assert "agent-ops integrate" in text
    # A merged entry whose commit is not on the integration branch is no merge.
    tip = integration.ensure_integration(setup.repo, setup.run, GIT).tip
    side = tree_with_commit(setup, "side")
    merged_entry(setup, "a", head(side))
    assert take(setup, "f", "s2", NOW) == "deps"
    merged_entry(setup, "a", tip)
    assert claims.why_not(setup.repo, setup.run, "f", NOW) is None
    assert isinstance(take(setup, "f", "s2", NOW), claims.Claim)


def test_skeleton_done_but_unmerged_keeps_the_rest_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch, plan=SKELETON_PLAN)
    assert isinstance(take(setup, "s", "s1", NOW), claims.Claim)
    finish(setup, "s")
    assert take(setup, "b", "s2", NOW + 2) == "skeleton"
    assert "merged" in claims.refusal_text(setup.run, "b", "skeleton")
    tip = integration.ensure_integration(setup.repo, setup.run, GIT).tip
    merged_entry(setup, "s", tip)
    assert isinstance(take(setup, "b", "s2", NOW + 2), claims.Claim)


def test_claim_refused_before_approval(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    units.approval_path(setup.run).unlink()
    assert take(setup, "a", "s1", NOW) == "unapproved"


# ------------------------------------------------------------ the hook claim


def test_refused_hook_claim_allows_reads_and_the_claim_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    tree = worktree(setup, "f")
    text = reason(write(setup, tree, "w1", tree / "src/x.py", at=NOW + 1, unit="f"))
    assert "unit f cannot be claimed" in text
    assert "depends on" in text
    assert "Try unit" not in text
    read = send(
        setup,
        "PreToolUse",
        tree,
        "w1",
        at=NOW + 2,
        unit="f",
        tool="Read",
        tool_input={"file_path": str(tree / "agent-practice-sprawl.toml")},
    )
    assert read == ""
    pre = send(
        setup,
        "PreToolUse",
        tree,
        "w1",
        at=NOW + 3,
        unit="f",
        tool="Bash",
        tool_input={"command": "agent-ops claim a"},
    )
    assert pre == ""
    assert not entries(setup, "claim")


def test_renew_once_a_minute_and_release(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    tree = worktree(setup, "b")
    assert (
        write(setup, tree, "w1", tree / "src/proofs/n.py", at=NOW + 1, unit="b") == ""
    )
    held = claims.held_by(setup.repo, setup.run, "w1")
    assert held is not None
    assert held.unit == "b"
    assert held.worktree == str(tree)
    assert held.branch == f"run/{setup.run}/b"
    assert held.base == head(tree)
    assert held.renewed == NOW + 1
    _ = send(setup, "PreToolUse", tree, "w1", at=NOW + 30, unit="b", tool="Read")
    renewed = claims.held_by(setup.repo, setup.run, "w1")
    assert renewed is not None
    assert renewed.renewed == NOW + 1  # less than a minute later
    _ = send(setup, "PreToolUse", tree, "w1", at=NOW + 62, unit="b", tool="Read")
    renewed = claims.held_by(setup.repo, setup.run, "w1")
    assert renewed is not None
    assert renewed.renewed == NOW + 62
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "w1")
    assert cli.main(["release"], now=NOW + 70, cwd=str(tree)) == 0
    assert claims.held_by(setup.repo, setup.run, "w1") is None
    assert status_of(setup, "b") == "todo"
    assert len(entries(setup, "release")) == 1
    # After the release the session is in no claimed unit: it may read and
    # run agent-ops, but not write, and it does not claim its unit again.
    text = reason(
        write(setup, tree, "w1", tree / "src/proofs/n.py", at=NOW + 80, unit="b")
    )
    assert "no longer holds unit b" in text
    assert "its claim was released" in text
    assert "agent-ops claim" in text
    read = send(
        setup,
        "PreToolUse",
        tree,
        "w1",
        at=NOW + 81,
        unit="b",
        tool="Read",
        tool_input={"file_path": str(tree / "agent-practice-sprawl.toml")},
    )
    assert read == ""
    assert shell(setup, "PreToolUse", tree, "w1", "agent-ops status", at=NOW + 82) == ""
    assert claims.held_by(setup.repo, setup.run, "w1") is None


@pytest.mark.parametrize(
    "provider",
    ["CLAUDE_CODE_SESSION_ID", "CODEX_THREAD_ID", "ANTIGRAVITY_CONVERSATION_ID"],
)
def test_cli_claim_picks_first_claimable_and_need_appends(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    provider: str,
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    tree = worktree(setup, "any")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "w9")
    assert cli.main(["claim"], now=NOW, cwd=str(tree)) == 0
    assert "Unit a" in capsys.readouterr().out
    assert cli.main(["claim", "b"], now=NOW, cwd=str(tree)) == 1
    assert "worktree" in capsys.readouterr().err
    with monkeypatch.context() as worker:
        worker.delenv("CLAUDE_CODE_SESSION_ID")
        worker.setenv(provider, "w9")
        if provider == "ANTIGRAVITY_CONVERSATION_ID":
            assert bind_session("w9", setup.run)
            worker.setenv("AGENT_RUNS_RUN_ID", "wrong-run")
            assert cli.main(["need", "refused"], now=NOW, cwd=str(tree)) == 1
            worker.setenv("AGENT_RUNS_RUN_ID", setup.run)
        assert cli.main(["need", "a helper in proofs"], now=NOW, cwd=str(tree)) == 0
    needs = entries(setup, "need")
    assert len(needs) == 1
    assert needs[0].fields == {
        "session": "w9",
        "unit": "a",
        "text": "a helper in proofs",
    }
    # A hook call while it holds a; after the release its writes are denied,
    # and AGENT_RUNS_UNIT=c is never claimed on its own.
    assert write(setup, tree, "w9", tree / "src/core/x.py", at=NOW + 1, unit="c") == ""
    assert cli.main(["release"], now=NOW + 2, cwd=str(tree)) == 0
    text = reason(
        write(setup, tree, "w9", tree / "src/core/x.py", at=NOW + 3, unit="c")
    )
    assert "no longer holds unit a" in text
    assert claims.held_by(setup.repo, setup.run, "w9") is None
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID")
    assert cli.main(["claim"], now=NOW, cwd=str(tree)) == 1
    assert "which session" in capsys.readouterr().err


def test_restore_derives_claimed_from_claim_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    assert isinstance(take(setup, "a", "s1", NOW), claims.Claim)
    assert units.set_status(setup.repo, setup.run, "a", "todo")
    assert units.set_status(setup.repo, setup.run, "c", "claimed")  # by hand
    assert cli.main(["units", "restore"], now=NOW + 1, cwd=str(setup.repo)) == 0
    assert status_of(setup, "a") == "claimed"
    assert status_of(setup, "c") == "todo"
    assert claims.next_claimable(setup.repo, setup.run, NOW + 1) == ["b", "c", "d", "e"]


def test_renewing_an_expired_claim_needs_room_under_the_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    for index, unit in enumerate("abcd"):
        assert isinstance(take(setup, unit, f"s{index}", NOW), claims.Claim)
    late = NOW + TTL + 1
    for unit in "abce":
        assert isinstance(take(setup, unit, f"n{unit}", late), claims.Claim)
    # d expired and nobody took it over, but four other claims are live.
    assert not claims.renew(setup.repo, setup.run, "d", "s3", late + 1)
    assert claims.release(setup.repo, setup.run, "e", "ne", late + 2)
    assert claims.renew(setup.repo, setup.run, "d", "s3", late + 3)


def test_old_holder_told_after_takeover(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    first, second = worktree(setup, "b"), worktree(setup, "b-again")
    assert (
        write(setup, first, "w1", first / "src/proofs/n.py", at=NOW + 1, unit="b") == ""
    )
    late = NOW + 1 + TTL + 1
    assert (
        write(setup, second, "w2", second / "src/proofs/n.py", at=late, unit="b") == ""
    )
    held = claims.held_by(setup.repo, setup.run, "w2")
    assert held is not None
    assert held.unit == "b"
    text = reason(write(setup, first, "w1", first / "src/proofs/n.py", at=late + 1))
    assert "no longer holds unit b" in text
    assert "session w2 took it over" in text
    # A session with no claim may not write in a worktree someone holds.
    other = reason(
        write(setup, setup.repo, "w3", second / "src/proofs/n.py", at=late + 2)
    )
    assert "worktree of unit b" in other
    assert "w2" in other


def test_claim_renewed_while_paused_or_held(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    tree = worktree(setup, "b")
    assert (
        write(setup, tree, "w1", tree / "src/proofs/n.py", at=NOW + 1, unit="b") == ""
    )
    with locked_run(setup.run) as run:
        assert run is not None
        run.status = "paused"
    assert reason(write(setup, tree, "w1", tree / "src/proofs/n.py", at=NOW + 100))
    held = claims.held_by(setup.repo, setup.run, "w1")
    assert held is not None
    assert held.renewed == NOW + 100
    with locked_run(setup.run) as run:
        assert run is not None
        run.status = "running"
    assert units.set_status(setup.repo, setup.run, "c", "done")  # no record: held
    assert reason(write(setup, tree, "w1", tree / "src/proofs/n.py", at=NOW + 900))
    held = claims.held_by(setup.repo, setup.run, "w1")
    assert held is not None
    assert held.renewed == NOW + 900


def test_claim_refused_in_main_checkout(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    assert take(setup, "a", "s1", NOW, tree=str(setup.repo)) == "main-checkout"
    text = reason(
        write(
            setup, setup.repo, "w1", setup.repo / "src/core/a.py", at=NOW + 1, unit="a"
        )
    )
    assert "main checkout" in text
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "w2")
    assert cli.main(["claim", "a"], now=NOW + 2, cwd=str(setup.repo)) == 1
    assert "main checkout" in capsys.readouterr().err
    assert claims.live_units(setup.repo, setup.run, NOW + 3) == frozenset()


def test_unblock_lets_the_unit_be_claimed_again_in_its_worktree(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    tree = worktree(setup, "b")
    assert isinstance(take(setup, "b", "s1", NOW, tree=str(tree)), claims.Claim)
    assert units.set_status(setup.repo, setup.run, "b", "blocked")
    later = NOW + TTL + 1
    assert take(setup, "b", "s2", later, tree=str(tree)) == "blocked"
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "s9")
    assert cli.main(["units", "unblock", "b"], now=later, cwd=str(setup.repo)) == 0
    assert status_of(setup, "b") == "todo"
    unblocked = entries(setup, "unblock")
    assert [e.fields["unit"] for e in unblocked] == ["b"]
    _ = capsys.readouterr()
    assert cli.main(["units", "unblock", "b"], now=later, cwd=str(setup.repo)) == 1
    assert "not blocked" in capsys.readouterr().err
    assert cli.main(["units", "unblock", "zz"], now=later, cwd=str(setup.repo)) == 1
    again = take(setup, "b", "s2", later, tree=str(tree))
    assert isinstance(again, claims.Claim)
    assert again.worktree == str(tree)


def test_remote_claim_retained_through_inventory_loss_and_drain(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agent_ops import fleet, unit_rows

    plan = """## Units

| id | title | modules | depends_on | skeleton | check | machine |
|----|-------|---------|------------|----------|-------|---------|
| a | Core | core | - | no | `true` | remote |
"""
    with pytest.raises(ValueError, match="machine"):
        unit_rows.placement("elsewhere")
    setup = make_run(tmp_path, monkeypatch, plan=plan)
    repo, run = setup.repo, setup.run
    tree = str(worktree(setup, "a"))
    assert claims.why_not(repo, run, "a", NOW) == "machine"
    assert not claims.next_claimable(repo, run, NOW)
    assert take(setup, "a", "local", NOW, tree=tree) == "machine"

    def reserve(holder: str, now: float) -> claims.Claim | str:
        return claims.claim(
            repo,
            run,
            "a",
            holder,
            tree,
            f"run/{run}/a",
            now,
            base=head(repo),
            machine="remote",
        )

    first = reserve("first", NOW)
    assert isinstance(first, claims.Claim)
    assert not claims.renew(repo, run, "a", "first", NOW + 60)
    assert claims.renew(repo, run, "a", "first", NOW + 60, machine="remote")
    later = NOW + TTL + 120
    assert claims.tick_claim_units(
        claims.TickClaims(repo, run, later, {"a"}, False),
        lambda _: CommandResult(0, '{"result":{"agents":[]}}'),
    ) == {"a"}
    assert reserve("second", later) == "taken"
    assert not claims.release(repo, run, "a", "first", later)
    _ = fleet.drain(run, grace_s=1, now=later)
    assert "exit unconfirmed" in " ".join(fleet.drain_report(run, now=later + 2))
    assert not claims.release_remote(repo, run, first, later)
    current = claims.held_by(repo, run, "first")
    assert current is not None
    assert claims.release_remote(repo, run, current, later)
    assert "complete" in " ".join(fleet.drain_report(run, now=later + 3))


def test_remote_pilot_collect_and_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import importlib.util
    from pathlib import Path

    from _claims_helpers import git

    source = Path(__file__).resolve().parents[2] / "scripts/remote-unit.py"
    spec = importlib.util.spec_from_file_location("remote_unit", source)
    assert spec is not None
    assert spec.loader is not None
    pilot = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(pilot)
    plan = """## Units

| id | title | modules | depends_on | skeleton | check | machine |
|----|-------|---------|------------|----------|-------|---------|
| a | Core | core | - | no | `true` | remote |
"""
    setup = make_run(tmp_path, monkeypatch, plan=plan)
    repo, run = setup.repo, setup.run
    _ = git(repo, "branch", f"run/{run}/integration")
    tree = tree_with_commit(setup, "scratch")
    attempt = f"{run}/a/job-1"
    calls: list[str] = []

    def fake(action: str, identity: str, base: str) -> None:
        if identity.endswith("/failed-preflight"):
            raise OSError("prepare failed")
        assert identity == attempt
        assert base == head(repo)
        calls.append(action)
        if action == "collect":
            _ = git(repo, "branch", f"agent-ops/{identity}", head(tree))

    monkeypatch.chdir(repo)
    monkeypatch.setattr("platform.node", lambda: "workstation")
    monkeypatch.setenv("AGENT_OPS_MAIN_HOST", "workstation")
    monkeypatch.setattr(pilot, "pilot", fake)

    def full(_path: Path, _text: str) -> None:
        assert _path.name == "active"
        assert claims.held_by(repo, run, _text)
        raise OSError("slot write failed")

    with monkeypatch.context() as patch:
        patch.setattr(pilot.runs, "atomic_write", full)
        with pytest.raises(OSError, match="slot write failed"):
            pilot.coordinate("run", f"{run}/a/failed-slot")
    assert not claims.live_claims(repo, run, NOW)
    assert status_of(setup, "a") == "todo"
    assert not calls
    with pytest.raises(OSError, match="prepare failed"):
        pilot.coordinate("run", f"{run}/a/failed-preflight")
    assert not claims.live_claims(repo, run, NOW)
    pilot.coordinate("run", attempt)
    assert claims.held_by(repo, run, attempt)
    with pytest.raises(ValueError, match="Wrong active"):
        pilot.coordinate("finish", f"{run}/a/job-2")
    pilot.coordinate("finish", attempt)
    assert calls == ["prepare", "run", "collect"]
    assert claims.held_by(repo, run, attempt) is None
    assert status_of(setup, "a") == "done"

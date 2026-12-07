"""Tests for drain, the drain report and the one-screen status (plan 2b, task 5)."""

from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, cast

import pytest
from agent_runs import claims, cli, collide, fleet, hook, ledger, paths, units
from agent_runs.commands import CommandResult, make_runner
from agent_runs.declare import parse_short
from agent_runs.integration import ensure_integration
from agent_runs.runs import create_run, load_run

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

NOW = 1_800_000_000.0
GRACE = 600.0

PLAN = """# A plan

## Units

| id | title | modules | depends_on | skeleton | check |
|----|-------|---------|------------|----------|-------|
| a | Core | core | - | no | `true` |
| b | Proofs | proofs | - | no | `true` |
| c | Reports | reports | - | no | `true` |
| d | Dee | dee | - | no | `true` |
| e | Eee | eee | - | no | `true` |
| f | Eff | eff | a | no | `true` |
"""

GROWTH = """[growth]
tests = ["tests/**"]

[[module]]
name = "core"
paths = ["src/core/**"]
budget_lines = 1000
reason = "core"

[[module]]
name = "proofs"
paths = ["src/proofs/**"]
budget_lines = 1000
reason = "proofs"

[[module]]
name = "reports"
paths = ["src/reports/**"]
budget_lines = 1000
reason = "reports"

[[module]]
name = "dee"
paths = ["src/dee/**"]
budget_lines = 1000
reason = "dee"

[[module]]
name = "eee"
paths = ["src/eee/**"]
budget_lines = 1000
reason = "eee"

[[module]]
name = "eff"
paths = ["src/eff/**"]
budget_lines = 1000
reason = "eff"
"""


@dataclass(frozen=True)
class Setup:
    repo: Path
    run: str

    @property
    def folder(self) -> Path:
        found = units.units_dir(self.repo, self.run)
        assert found is not None
        return found


@pytest.fixture(autouse=True)
def state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    empty = tmp_path / "gitconfig"
    _ = empty.write_text("")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(empty))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for key in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{key}_NAME", "Test")
        monkeypatch.setenv(f"GIT_{key}_EMAIL", "test@example.invalid")
    for key in ("CLAUDE_CODE_SESSION_ID", "CODEX_THREAD_ID", "AGENT_RUNS_UNIT"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(hook, "progress_stamp", lambda _run, _repos: (0.0, ""))


def git(cwd: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True
    )
    return done.stdout.strip()


def make_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, approve: bool = True
) -> Setup:
    repo = tmp_path / "repo"
    files = {
        "docs/plans/x.md": PLAN,
        ".gitignore": ".worktrees/\n",
        "agent-practice-sprawl.toml": GROWTH,
        "src/core/a.py": "core\n",
        "src/proofs/p.py": "proofs\n",
    }
    for name, text in files.items():
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        _ = (repo / name).write_text(text)
    _ = git(repo, "init", "-q", "-b", "main")
    _ = git(repo, "add", "-A")
    _ = git(repo, "commit", "-q", "-m", "init")
    run = parse_short("8h parallel job", NOW)
    create_run(run)
    monkeypatch.setenv("AGENT_RUNS_RUN_ID", run.id)
    assert cli.main(["units", "init", "docs/plans/x.md"], now=NOW, cwd=str(repo)) == 0
    found = units.load_units(repo, run.id)
    assert found is not None
    if approve:
        assert units.record_approval(repo, run.id, units.approve_phrase(found), NOW)
    return Setup(repo.resolve(), run.id)


def worktree(setup: Setup, name: str) -> Path:
    path = setup.repo / ".worktrees" / f"run-{setup.run}-{name}"
    _ = git(
        setup.repo, "worktree", "add", "-q", "-b", f"run/{setup.run}/{name}", str(path)
    )
    return path


def send(
    setup: Setup,
    event: str,
    cwd: Path,
    session: str,
    *,
    at: float,
    unit: str = "",
    tool: str = "",
    tool_input: Mapping[str, object] | None = None,
) -> str:
    environ = {"AGENT_RUNS_RUN_ID": setup.run}
    if unit:
        environ["AGENT_RUNS_UNIT"] = unit
    data: dict[str, object] = {
        "session_id": session,
        "cwd": str(cwd),
        "hook_event_name": event,
        "prompt_id": "p1",
    }
    if tool:
        data["tool_name"] = tool
        data["tool_input"] = dict(tool_input or {})
    return hook.handle(
        "claude", event, data, environ=environ, now=at, runner=lambda _command: None
    )


def write(
    setup: Setup, cwd: Path, session: str, target: Path, *, at: float, unit: str = ""
) -> str:
    return send(
        setup,
        "PreToolUse",
        cwd,
        session,
        at=at,
        unit=unit,
        tool="Write",
        tool_input={"file_path": str(target), "content": "x"},
    )


def shell(setup: Setup, cwd: Path, session: str, command: str, *, at: float) -> str:
    return send(
        setup,
        "PreToolUse",
        cwd,
        session,
        at=at,
        tool="Bash",
        tool_input={"command": command},
    )


def reason(reply: str) -> str:
    assert reply, "expected a deny"
    data = cast("dict[str, dict[str, str]]", json.loads(reply))
    assert data["hookSpecificOutput"]["permissionDecision"] == "deny"
    return data["hookSpecificOutput"]["permissionDecisionReason"]


def claim_a(setup: Setup, session: str = "w1") -> Path:
    """Session ``session`` claims unit a through its first hook call."""
    tree = worktree(setup, "a")
    assert (
        write(setup, tree, session, tree / "src/core/new.py", at=NOW + 1, unit="a")
        == ""
    )
    assert claims.held_by(setup.repo, setup.run, session) is not None
    return tree


# --------------------------------------------------------------------- drain


def test_drain_denies_new_work_and_asks_for_wip_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    tree = claim_a(setup)
    result = fleet.drain(setup.run, now=NOW + 10)
    assert result.grace_s == GRACE
    run = load_run(setup.run)
    assert run is not None
    assert (run.status, run.draining_since) == ("draining", NOW + 10)
    exact = (
        "Commit your work as WIP on your branch, run `agent-runs release`, then stop."
        " Run each as its own command."
    )
    assert (
        reason(write(setup, tree, "w1", tree / "src/core/b.py", at=NOW + 11)) == exact
    )
    assert reason(shell(setup, tree, "w1", "touch src/core/c.py", at=NOW + 12)) == exact
    # What the worker needs to comply stays open.
    read = send(
        setup, "PreToolUse", tree, "w1", at=NOW + 13, tool="Read",
        tool_input={"file_path": str(tree / "src/core/a.py")},
    )  # fmt: skip
    assert read == ""
    assert shell(setup, tree, "w1", "git status --short", at=NOW + 14) == ""
    assert shell(setup, tree, "w1", "git add -A", at=NOW + 15) == ""
    assert shell(setup, tree, "w1", 'git commit -m "WIP"', at=NOW + 16) == ""
    assert shell(setup, tree, "w1", "agent-runs release", at=NOW + 17) == ""
    assert send(setup, "Stop", tree, "w1", at=NOW + 18) == ""
    # A commit outside its own worktree is not part of the wind-down.
    assert (
        reason(shell(setup, setup.repo, "w1", 'git commit -m "x"', at=NOW + 19))
        == exact
    )


LIVE_CHAIN = (
    "git status --short; git diff --quiet && git diff --cached --quiet "
    '|| git commit -qam "WIP: report" ; '
    "/mnt/work/projects/agent-plugins/.worktrees/agent-runs/marketplace/plugins/"
    "agent-runs/scripts/agent-runs release"
)


def test_drain_allows_the_chained_wip_commit_and_release(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    tree = claim_a(setup)
    _ = fleet.drain(setup.run, now=NOW + 10)
    assert shell(setup, tree, "w1", LIVE_CHAIN, at=NOW + 11) == ""
    assert (
        shell(
            setup, tree, "w1", "git status && git log --oneline\ngit diff", at=NOW + 12
        )
        == ""
    )
    assert shell(setup, tree, "w1", "git add -A; agent-runs release", at=NOW + 13) == ""


@pytest.mark.parametrize(
    "command",
    [
        "git status; rm x",
        "git status && echo hi > f",
        "git commit -am x; curl http://example.com",
        "git status; git log | cat",
        "git status; git -C /tmp status",
        "git status; git -c core.pager=x log",
        "git status && (git log)",
        "git status; echo $(id)",
        "git status; echo `id`",
        "git status; agent-runs release --force",
        "git status; agent-runs claim a",
        "git status &",
        "git status;\nrm x",
        "git status;",
    ],
)
def test_drain_denies_a_chain_with_a_disallowed_part(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    tree = claim_a(setup)
    _ = fleet.drain(setup.run, now=NOW + 10)
    assert reason(shell(setup, tree, "w1", command, at=NOW + 11)).startswith("Commit")


def test_drain_denies_a_chained_commit_outside_the_worktree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    _ = claim_a(setup)
    _ = fleet.drain(setup.run, now=NOW + 10)
    chain = "git status; git commit -am x; agent-runs release"
    assert reason(shell(setup, setup.repo, "w1", chain, at=NOW + 11)).startswith(
        "Commit"
    )


def test_drain_lets_a_held_plan_commit_wip_and_stops_the_released_worker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    tree = claim_a(setup)
    _ = fleet.drain(setup.run, now=NOW + 10)
    plan = setup.repo / "docs/plans/x.md"
    _ = plan.write_text(f"{PLAN}\nChanged by someone.\n")  # clears the approval
    assert shell(setup, tree, "w1", 'git commit -m "WIP"', at=NOW + 11) == ""
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "w1")
    _ = capsys.readouterr()
    assert cli.main(["release"], now=NOW + 12, cwd=str(tree)) == 0
    text = reason(write(setup, tree, "w1", tree / "src/core/b.py", at=NOW + 13))
    assert "draining" in text
    assert "no longer holds unit a" in text
    assert text.endswith("then stop.")
    run = load_run(setup.run)
    assert run is not None
    report = Path(run.report)
    assert write(setup, tree, "w1", report, at=NOW + 14) == ""


def test_drain_refuses_new_claims_and_spawns_but_not_the_integrator(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    _ = fleet.drain(setup.run, now=NOW + 10)
    other = worktree(setup, "b")
    # A new session with a unit in its environment does not claim it.
    assert (
        write(setup, other, "w2", other / "src/proofs/z.py", at=NOW + 11, unit="b")
        == ""
    )
    assert claims.held_by(setup.repo, setup.run, "w2") is None
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "w2")
    _ = capsys.readouterr()
    assert cli.main(["claim", "b"], now=NOW + 12, cwd=str(other)) == 1
    assert cli.main(["spawn", "b"], now=NOW + 12) == 1
    assert "draining" in capsys.readouterr().err
    # Sessions with no claim work as before, so integrate may still run.
    assert shell(setup, setup.repo, "w3", "agent-runs integrate", at=NOW + 13) == ""


def test_drain_needs_a_running_run_and_keeps_its_first_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    first = fleet.drain(setup.run, 30.0, now=NOW + 10)
    again = fleet.drain(setup.run, 99.0, now=NOW + 50)
    assert (again.since, again.grace_s, again.already) == (NOW + 10, 30.0, True)
    assert first.ends == NOW + 40
    other = parse_short("8h other", NOW)
    other.status = "paused"
    other.units_repo = str(setup.repo)
    create_run(other)
    with pytest.raises(fleet.FleetError, match="paused"):
        _ = fleet.drain(other.id, now=NOW)


def test_old_run_records_load_without_the_drain_fields(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    path = paths.run_dir(setup.run) / "run.json"
    data = cast("dict[str, object]", json.loads(path.read_text()))
    _ = data.pop("draining_since")
    _ = data.pop("drain_grace_s")
    _ = path.write_text(json.dumps(data))
    run = load_run(setup.run)
    assert run is not None
    assert (run.draining_since, run.drain_grace_s) == (None, GRACE)


# ------------------------------------------------------------- drain report


class FakeCollie:
    """Stands in for ``collie``: records each call and answers ``who``."""

    def __init__(
        self,
        rows: Sequence[Mapping[str, str]],
        *,
        send_code: int = 0,
        send_out: str = "",
    ) -> None:
        self.rows: list[Mapping[str, str]] = list(rows)
        self.send_code: int = send_code
        self.send_out: str = send_out
        self.calls: list[list[str]] = []

    def __call__(self, args: Sequence[str]) -> CommandResult:
        self.calls.append(list(args))
        if args[:2] == ["walky", "who"]:
            return CommandResult(0, json.dumps(self.rows))
        if args[:2] == ["walky", "send"]:
            return CommandResult(
                self.send_code, self.send_out, "refused" if self.send_code else ""
            )
        return CommandResult(2, "", "unknown")

    def sends(self) -> list[list[str]]:
        return [call for call in self.calls if call[:2] == ["walky", "send"]]


def test_drain_report_lists_holders_and_sends_walky(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    for unit, pane in (("a", "w1:p2"), ("b", "w1:p3")):
        ledger.append(setup.folder, "spawn", NOW, unit=unit, pane=pane, agent="x")
    for unit, holder in (("a", "sess-a"), ("b", "sess-b")):
        got = claims.claim(
            setup.repo, setup.run, unit, holder, f"/wt/{unit}", f"run/{setup.run}/{unit}",
            NOW + 5, base="0" * 40,
        )  # fmt: skip
        assert not isinstance(got, str)
    _ = fleet.drain(setup.run, GRACE, now=NOW + 10)
    collie = FakeCollie([{"address": "crew-1/w1:p2#abcd"}])
    early = fleet.drain_report(setup.run, now=NOW + 100, collie=collie)
    assert "grace period" in early[0]
    assert not collie.calls
    lines = fleet.drain_report(setup.run, now=NOW + 10 + GRACE + 1, collie=collie)
    text = "\n".join(lines)
    assert "2 session(s) still hold claims" in text
    assert "Unit a: session sess-a" in text
    assert "Messaged crew-1/w1:p2#abcd" in text
    assert "Unit b: session sess-b" in text
    assert "Unreachable: no WalkyTalky address has that pane" in text
    assert "herdr pane close w1:p3" in text
    sent = collie.sends()
    assert sent == [
        [
            "walky", "send", "crew-1/w1:p2#abcd", "--subject", fleet.WALKY_SUBJECT,
            f"Run {setup.run} is draining. {fleet.DRAIN_TEXT}",
        ]
    ]  # fmt: skip
    assert 4 <= len(fleet.WALKY_SUBJECT.split()) <= 6


def _one_holder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    setup = make_run(tmp_path, monkeypatch)
    ledger.append(setup.folder, "spawn", NOW, unit="a", pane="w1:p2", agent="x")
    got = claims.claim(
        setup.repo, setup.run, "a", "sess-a", "/wt/a", f"run/{setup.run}/a",
        NOW + 5, base="0" * 40,
    )  # fmt: skip
    assert not isinstance(got, str)
    _ = fleet.drain(setup.run, GRACE, now=NOW + 10)
    return setup.run


LATE = NOW + 10 + GRACE + 1
ADDRESS = {"address": "crew-1/w1:p2#abcd"}
WAKE_HINT = "Re-run with --wake to type it into the session."


def test_drain_report_shows_inbox_receipt_with_wake_hint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = _one_holder(tmp_path, monkeypatch)
    collie = FakeCollie([ADDRESS], send_out="waiting in the inbox, not typed\n")
    text = "\n".join(fleet.drain_report(run, now=LATE, collie=collie))
    assert "Messaged crew-1/w1:p2#abcd: waiting in the inbox, not typed." in text
    assert WAKE_HINT in text
    assert "--wake" not in collie.sends()[0]


def test_drain_report_shows_typed_receipt_without_hint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = _one_holder(tmp_path, monkeypatch)
    collie = FakeCollie([ADDRESS], send_out="typed into the pane\n")
    text = "\n".join(fleet.drain_report(run, now=LATE, collie=collie))
    assert "Messaged crew-1/w1:p2#abcd: typed into the pane." in text
    assert "--wake" not in text


def test_drain_report_wake_reaches_collie_argv(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = _one_holder(tmp_path, monkeypatch)
    collie = FakeCollie([ADDRESS], send_out="typed into the pane")
    _ = fleet.drain_report(run, now=LATE, collie=collie, wake=True)
    (argv,) = collie.sends()
    assert argv[:4] == ["walky", "send", "crew-1/w1:p2#abcd", "--wake"]
    assert argv[argv.index("--subject") + 1] == fleet.WALKY_SUBJECT
    assert len(fleet.WALKY_SUBJECT) <= 48


def test_drain_report_with_no_collie_or_no_holders(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    assert "not draining" in fleet.drain_report(setup.run, now=NOW)[0]
    _ = fleet.drain(setup.run, 0.0, now=NOW)
    assert "no session holds a claim" in fleet.drain_report(setup.run, now=NOW + 1)[0]
    ledger.append(setup.folder, "spawn", NOW, unit="a", pane="w1:p2", agent="x")
    got = claims.claim(
        setup.repo, setup.run, "a", "sess-a", "/wt/a", f"run/{setup.run}/a",
        NOW + 2, base="0" * 40,
    )  # fmt: skip
    assert not isinstance(got, str)
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    assert fleet.find_collie(tmp_path / "home") is None
    failing = FakeCollie([{"address": "crew-1/w1:p2#abcd"}], send_code=1)
    text = "\n".join(fleet.drain_report(setup.run, now=NOW + 3, collie=failing))
    assert "Not sent to crew-1/w1:p2#abcd: refused" in text
    assert "herdr pane close w1:p2" in text


def test_find_collie_falls_back_to_local_bin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    binary = tmp_path / "home" / ".local" / "bin" / "collie"
    binary.parent.mkdir(parents=True)
    _ = binary.write_text("#!/bin/sh\necho '[]'\n")
    binary.chmod(0o755)
    runner = fleet.find_collie(tmp_path / "home")
    assert runner is not None
    assert runner(["walky", "who", "--json"]).stdout.strip() == "[]"


# -------------------------------------------------------------------- status


def test_status_one_screen(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    folder = setup.folder
    # a is merged, b is claimed, c is blocked, d is done, e and f are todo.
    for unit in ("a", "d"):
        approval = units.load_approval(setup.run)
        assert approval is not None
        row = next(u for u in approval.units.units if u.id == unit)
        units.record_done(setup.run, unit, row.check, NOW)
        assert units.set_status(setup.repo, setup.run, unit, "done")
    tip = ensure_integration(setup.repo, setup.run, make_runner("git")).tip
    ledger.append(folder, "merged", NOW + 1, unit="a", commit=tip, previous="0")
    # A merged entry whose commit is not on the integration branch is no merge.
    ledger.append(folder, "merged", NOW + 1, unit="d", commit="f" * 40)
    assert units.set_status(setup.repo, setup.run, "c", "blocked")
    ledger.append(
        folder,
        "blocked",
        NOW + 2,
        unit="c",
        reason="check",
        text="check failed: pytest",
    )
    got = claims.claim(
        setup.repo, setup.run, "b", "sess-bbbbbbbb", "/wt/b", f"run/{setup.run}/b",
        NOW + 60, base="0" * 40,
    )  # fmt: skip
    assert not isinstance(got, str)
    ledger.append(
        folder, collide.COLLISION, NOW + 3, branch=f"run/{setup.run}/b",
        other=f"run/{setup.run}/e", paths=["src/x.py"],
    )  # fmt: skip
    _ = fleet.drain(setup.run, now=NOW + 70)
    text = fleet.status(setup.run, now=NOW + 120)
    lines = text.splitlines()
    assert len(lines) <= 40
    by_unit = {line.split()[0]: line for line in lines if line.startswith("  ")}
    assert "merged" in by_unit["a"]
    assert tip[:7] in by_unit["a"]
    assert "claimed" in by_unit["b"]
    assert "sess-bbb" in by_unit["b"]
    assert "renewed 1m ago" in by_unit["b"]
    assert "blocked" in by_unit["c"]
    assert "check failed: pytest" in by_unit["c"]
    assert "done" in by_unit["d"]
    assert "todo" in by_unit["e"]
    assert "todo" in by_unit["f"]
    assert "Collisions:" in text
    assert f"run/{setup.run}/b vs run/{setup.run}/e: src/x.py" in text
    assert "Merged: 1 of 6." in text
    assert "Agents: 0 of" in text
    assert "Last progress: none yet." in text
    assert "Draining since" in text
    assert "Plan: approved" in text
    # `agent-runs status` shows the same view for a run with units.
    _ = capsys.readouterr()
    assert cli.main(["status", setup.run], now=NOW + 120) == 0
    assert "Collisions:" in capsys.readouterr().out


def test_status_names_the_approval_phrase_before_approval(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch, approve=False)
    found = units.load_units(setup.repo, setup.run)
    assert found is not None
    assert units.approve_phrase(found) in fleet.status(setup.run, now=NOW)


def test_status_of_a_run_without_units_is_the_plan_2_view(
    capsys: pytest.CaptureFixture[str],
) -> None:
    run = parse_short("8h plain", NOW)
    create_run(run)
    _ = capsys.readouterr()
    assert cli.main(["status", run.id], now=NOW) == 0
    shown = capsys.readouterr().out.splitlines()
    assert shown == fleet.run_lines(run, now=NOW)
    assert len(shown) == 5
    assert "Blockers: none." in shown

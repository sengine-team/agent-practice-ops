"""Tests for spawning workers in herdr and the integration branch (plan 2b, task 3)."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import textwrap
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

import pytest
from agent_runs import claims, cli, ledger, units
from agent_runs.commands import CommandResult, make_runner
from agent_runs.declare import parse_short
from agent_runs.integration import (
    IntegrationError,
    ensure_integration,
    integration_branch,
)
from agent_runs.runs import create_run
from agent_runs.spawn import SpawnError, agent_name, spawn

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

NOW = 1_800_000_000.0
GIT = make_runner("git")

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


@dataclass
class Setup:
    repo: Path
    run: str


@dataclass
class FakeHerdr:
    """Answers herdr calls like the real one, and keeps every argument list."""

    panes: list[tuple[str, str]] = field(default_factory=list[tuple[str, str]])
    labels: dict[str, str] = field(default_factory=dict[str, str])
    fail: str = ""  # the "<noun> <verb>" to fail, such as "agent start"
    calls: list[list[str]] = field(default_factory=list[list[str]])

    def __call__(self, args: Sequence[str]) -> CommandResult:
        self.calls.append(list(args))
        verb = " ".join(args[:2])
        if verb == self.fail:
            return CommandResult(1, "", f"{verb}: refused")
        if verb == "pane list":
            panes = [
                {"pane_id": f"{ws}:p{i}", "workspace_id": ws, "cwd": cwd}
                for i, (ws, cwd) in enumerate(self.panes)
            ]
            return _reply({"type": "pane_list", "panes": panes})
        if verb == "workspace list":
            rows = [{"workspace_id": w, "label": n} for w, n in self.labels.items()]
            return _reply({"type": "workspace_list", "workspaces": rows})
        if verb == "tab create":
            ws = args[args.index("--workspace") + 1]
            return _reply(_created("tab_created", ws, f"{ws}:p9"))
        if verb == "workspace create":
            made = _created("workspace_created", "wNEW", "wNEW:p1")
            made["workspace"] = {"workspace_id": "wNEW", "label": "x"}
            return _reply(made)
        if verb == "agent start":
            return _reply({"type": "agent_started"})
        return CommandResult(2, "", f"unexpected {verb}")

    def names(self) -> list[str]:
        return [" ".join(call[:2]) for call in self.calls]


def _created(kind: str, workspace: str, pane: str) -> dict[str, object]:
    return {
        "type": kind,
        "tab": {"tab_id": f"{workspace}:t9", "workspace_id": workspace},
        "root_pane": {"pane_id": pane, "workspace_id": workspace, "focused": False},
    }


def _reply(result: dict[str, object]) -> CommandResult:
    return CommandResult(0, json.dumps({"id": "cli:x", "result": result}))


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


def git(cwd: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True
    )
    return done.stdout.strip()


def make_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, folder: str = "repo"
) -> Setup:
    """A committed repo whose plan is approved."""
    repo = tmp_path / folder
    files = {
        "docs/plans/x.md": PLAN,
        ".gitignore": ".worktrees/\n",
        "src/core/a.py": "core\n",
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
    assert units.record_approval(repo, run.id, units.approve_phrase(found), NOW)
    return Setup(repo.resolve(), run.id)


def _folder(setup: Setup) -> Path:
    found = units.units_dir(setup.repo, setup.run)
    assert found is not None
    return found


def test_spawn_creates_worktree_branch_and_tab_in_matching_workspace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    herdr = FakeHerdr(panes=[("w1", "/elsewhere"), ("w2", str(setup.repo))])
    start = git(setup.repo, "rev-parse", "HEAD")
    result = spawn(setup.repo, setup.run, "a", "claude", herdr, GIT, now=NOW)
    worktree = setup.repo / ".worktrees" / f"run-{setup.run}-a"
    branch = f"run/{setup.run}/a"
    assert result.worktree == worktree
    assert result.branch == branch
    assert (worktree / "src" / "core" / "a.py").is_file()
    assert git(worktree, "rev-parse", "--abbrev-ref", "HEAD") == branch
    # The worker branch starts at the integration tip, which starts at HEAD.
    integration = git(setup.repo, "rev-parse", integration_branch(setup.run))
    assert integration == start == git(worktree, "rev-parse", "HEAD")
    assert herdr.names() == ["pane list", "tab create", "agent start"]
    env = [
        *("--env", f"AGENT_RUNS_RUN_ID={setup.run}"),
        *("--env", f"AGENT_RUNS_REPO={setup.repo}"),
        *("--env", "AGENT_RUNS_UNIT=a"),
    ]
    assert herdr.calls[1] == [
        *("tab", "create", "--workspace", "w2", "--cwd", str(worktree)),
        *("--label", "a", "--no-focus", *env),
    ]
    name = agent_name(setup.run, "a")
    assert herdr.calls[2] == [
        *("agent", "start", name, "--kind", "claude", "--pane", "w2:p9")
    ]
    assert (result.workspace, result.pane, result.new_workspace) == (
        "w2",
        "w2:p9",
        False,
    )
    assert claims.live_claims(setup.repo, setup.run, NOW) == []  # spawn does not claim
    entries = [e for e in ledger.read(_folder(setup)) if e.kind == "spawn"]
    assert len(entries) == 1
    assert dict(entries[0].fields) == {
        "unit": "a",
        "agent_kind": "claude",
        "agent": name,
        "pane": "w2:p9",
        "workspace": "w2",
        "worktree": str(worktree),
        "branch": branch,
    }


def test_codex_gets_no_daemon(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    setup = make_run(tmp_path, monkeypatch)
    herdr = FakeHerdr(panes=[("w2", str(setup.repo))])
    _ = spawn(setup.repo, setup.run, "a", "codex", herdr, GIT, now=NOW)
    name = agent_name(setup.run, "a")
    assert herdr.calls[-1] == [
        *("agent", "start", name, "--kind", "codex", "--pane", "w2:p9"),
        *("--", "--no-daemon"),
    ]
    other = FakeHerdr(panes=[("w2", str(setup.repo))])
    _ = spawn(setup.repo, setup.run, "b", "grok", other, GIT, now=NOW)
    assert "--" not in other.calls[-1]


def test_env_passed_as_separate_env_arguments(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R15: each variable is its own ``--env K=V`` argument, never a shell string,
    so a value with spaces or quotes arrives intact."""
    setup = make_run(tmp_path, monkeypatch, folder='my repo\'s "copy"')
    herdr = FakeHerdr(panes=[("w2", str(setup.repo))])
    _ = spawn(setup.repo, setup.run, "a", "claude", herdr, GIT, now=NOW)
    tab = herdr.calls[1]
    pairs = [tab[i + 1] for i, arg in enumerate(tab) if arg == "--env"]
    assert pairs == [
        f"AGENT_RUNS_RUN_ID={setup.run}",
        f"AGENT_RUNS_REPO={setup.repo}",
        "AGENT_RUNS_UNIT=a",
    ]
    assert " " in str(setup.repo)
    assert "env" not in tab  # no `env VAR=...` command prefix


def test_new_workspace_when_no_pane_matches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    herdr = FakeHerdr(panes=[("w1", "/elsewhere")])
    result = spawn(setup.repo, setup.run, "a", "claude", herdr, GIT, now=NOW)
    worktree = setup.repo / ".worktrees" / f"run-{setup.run}-a"
    assert herdr.names() == ["pane list", "workspace create", "agent start"]
    assert herdr.calls[1][:6] == [
        *("workspace", "create", "--cwd", str(worktree), "--label", "repo")
    ]
    assert "--no-focus" in herdr.calls[1]
    assert "AGENT_RUNS_UNIT=a" in herdr.calls[1]
    assert (result.workspace, result.pane, result.new_workspace) == (
        "wNEW",
        "wNEW:p1",
        True,
    )
    assert herdr.calls[2][5:] == ["--pane", "wNEW:p1"]


def test_workspace_labelled_with_the_repo_name_wins(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    herdr = FakeHerdr(
        panes=[("w1", str(setup.repo)), ("w7", str(setup.repo))],
        labels={"w1": "scratch", "w7": "repo"},
    )
    result = spawn(setup.repo, setup.run, "a", "claude", herdr, GIT, now=NOW)
    assert result.workspace == "w7"
    assert herdr.names() == ["pane list", "workspace list", "tab create", "agent start"]


def test_main_checkout_matches_when_the_run_is_in_a_worktree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The units repo may be a linked worktree; panes in the main checkout match."""
    setup = make_run(tmp_path, monkeypatch)
    linked = setup.repo / ".worktrees" / "feature"
    _ = git(setup.repo, "worktree", "add", "-q", "-b", "feature", str(linked))
    herdr = FakeHerdr(panes=[("w3", str(setup.repo))])
    assert integration_branch("x") == "run/x/integration"
    result = spawn(linked.resolve(), setup.run, "a", "claude", herdr, GIT, now=NOW)
    assert result.workspace == "w3"


def test_refuses_existing_worktree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    herdr = FakeHerdr(panes=[("w2", str(setup.repo))])
    (setup.repo / ".worktrees" / f"run-{setup.run}-a").mkdir(parents=True)
    with pytest.raises(SpawnError, match="already exists"):
        _ = spawn(setup.repo, setup.run, "a", "claude", herdr, GIT, now=NOW)
    assert herdr.calls == []


def test_refuses_existing_branch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    herdr = FakeHerdr(panes=[("w2", str(setup.repo))])
    _ = git(setup.repo, "branch", f"run/{setup.run}/a")
    with pytest.raises(SpawnError, match="already exists"):
        _ = spawn(setup.repo, setup.run, "a", "claude", herdr, GIT, now=NOW)
    assert herdr.calls == []


def test_a_second_spawn_of_the_same_unit_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    herdr = FakeHerdr(panes=[("w2", str(setup.repo))])
    _ = spawn(setup.repo, setup.run, "a", "claude", herdr, GIT, now=NOW)
    with pytest.raises(SpawnError, match="already exists"):
        _ = spawn(setup.repo, setup.run, "a", "claude", herdr, GIT, now=NOW)


def test_the_claim_holder_may_respawn_into_its_worktree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    herdr = FakeHerdr(panes=[("w2", str(setup.repo))])
    first = spawn(setup.repo, setup.run, "a", "claude", herdr, GIT, now=NOW)
    base = git(first.worktree, "rev-parse", "HEAD")
    got = claims.claim(
        setup.repo,
        setup.run,
        "a",
        "s1",
        str(first.worktree),
        first.branch,
        NOW,
        base=base,
    )
    assert not isinstance(got, str)
    again = FakeHerdr(panes=[("w2", str(setup.repo))])
    result = spawn(setup.repo, setup.run, "a", "codex", again, GIT, now=NOW + 5)
    assert result.reused_worktree
    assert again.names() == ["pane list", "tab create", "agent start"]
    # A claim on the same unit in another worktree does not count as the same claim.
    other = tmp_path / "elsewhere"
    _ = git(setup.repo, "worktree", "add", "-q", "-b", "other", str(other))
    _ = claims.release(setup.repo, setup.run, "a", "s1", NOW + 6)
    held = claims.claim(
        setup.repo, setup.run, "a", "s2", str(other), "other", NOW + 7, base=base
    )
    assert not isinstance(held, str)
    with pytest.raises(SpawnError, match="already exists"):
        _ = spawn(setup.repo, setup.run, "a", "claude", again, GIT, now=NOW + 8)


def test_refuses_when_no_claimable_unit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    herdr = FakeHerdr(panes=[("w2", str(setup.repo))])
    with pytest.raises(SpawnError, match="not done yet"):
        _ = spawn(setup.repo, setup.run, "f", "claude", herdr, GIT, now=NOW)  # needs a
    with pytest.raises(SpawnError, match="no such unit"):
        _ = spawn(setup.repo, setup.run, "zz", "claude", herdr, GIT, now=NOW)
    with pytest.raises(SpawnError, match=r"\[a-z0-9-\]"):
        _ = spawn(setup.repo, setup.run, "A b", "claude", herdr, GIT, now=NOW)
    assert herdr.calls == []
    assert not (setup.repo / ".worktrees" / f"run-{setup.run}-f").exists()
    assert git(setup.repo, "branch", "--list", "run/*") == ""


def test_refuses_before_approval(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    units.approval_path(setup.run).unlink()
    herdr = FakeHerdr()
    with pytest.raises(SpawnError, match="not approved"):
        _ = spawn(setup.repo, setup.run, "a", "claude", herdr, GIT, now=NOW)
    assert herdr.calls == []


def test_refuses_at_the_workers_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    for unit in ("a", "b", "c", "d"):
        held = claims.claim(
            setup.repo,
            setup.run,
            unit,
            f"s-{unit}",
            f"/w/{unit}",
            f"run/{unit}",
            NOW,
            base="0" * 40,
        )
        assert not isinstance(held, str)
    herdr = FakeHerdr()
    with pytest.raises(SpawnError, match="most a run allows"):
        _ = spawn(setup.repo, setup.run, "e", "claude", herdr, GIT, now=NOW)
    assert herdr.calls == []


def test_agent_start_failure_reports_what_exists_and_removes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    herdr = FakeHerdr(panes=[("w2", str(setup.repo))], fail="agent start")
    with pytest.raises(SpawnError) as caught:
        _ = spawn(setup.repo, setup.run, "a", "claude", herdr, GIT, now=NOW)
    worktree = setup.repo / ".worktrees" / f"run-{setup.run}-a"
    text = str(caught.value)
    for expected in (str(worktree), f"run/{setup.run}/a", "w2:p9", "workspace w2"):
        assert expected in text
    assert "Nothing was removed" in text
    assert worktree.is_dir()
    assert git(setup.repo, "branch", "--list", f"run/{setup.run}/a") != ""
    assert [e for e in ledger.read(_folder(setup)) if e.kind == "spawn"] == []


def test_tab_create_failure_reports_the_worktree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    herdr = FakeHerdr(panes=[("w2", str(setup.repo))], fail="tab create")
    with pytest.raises(SpawnError, match="tab create failed") as caught:
        _ = spawn(setup.repo, setup.run, "a", "claude", herdr, GIT, now=NOW)
    assert f"run-{setup.run}-a" in str(caught.value)
    assert (setup.repo / ".worktrees" / f"run-{setup.run}-a").is_dir()


def test_agent_names_fit_herdr_rules() -> None:
    name = agent_name("r-20261123-a1b2c3d4", "proofs-and-reports-and-more-and-more-x")
    assert len(name) == 32
    assert name.startswith("ar-c3d4-")
    assert agent_name("r-zz", "a") == "ar-a"


def test_integration_base_is_recorded_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    first = ensure_integration(setup.repo, setup.run, GIT)
    assert first.base == first.tip == git(setup.repo, "rev-parse", "HEAD")
    record = json.loads((_folder(setup) / "integration.json").read_text())
    assert record["integration_base"] == first.base
    # HEAD moves on; the recorded base and the branch do not.
    _ = (setup.repo / "more.txt").write_text("more\n")
    _ = git(setup.repo, "add", "-A")
    _ = git(setup.repo, "commit", "-q", "-m", "more")
    second = ensure_integration(setup.repo, setup.run, GIT)
    assert second == first
    # The branch moves (a merge); the base stays, the tip follows.
    _ = git(setup.repo, "branch", "-f", first.branch, "HEAD")
    third = ensure_integration(setup.repo, setup.run, GIT)
    assert third.base == first.base
    assert third.tip == git(setup.repo, "rev-parse", "HEAD")


def test_integration_branch_without_a_record_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    _ = git(setup.repo, "branch", integration_branch(setup.run))
    with pytest.raises(IntegrationError, match="no recorded integration_base"):
        _ = ensure_integration(setup.repo, setup.run, GIT)


def test_a_stopped_call_is_finished_from_the_recorded_base(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    first = ensure_integration(setup.repo, setup.run, GIT)
    _ = git(
        setup.repo, "branch", "-D", first.branch
    )  # as if it stopped before `branch`
    _ = (setup.repo / "more.txt").write_text("more\n")
    _ = git(setup.repo, "add", "-A")
    _ = git(setup.repo, "commit", "-q", "-m", "more")
    again = ensure_integration(setup.repo, setup.run, GIT)
    assert again.tip == first.base


def test_runner_reports_a_missing_program(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", "")
    done = make_runner("herdr-not-installed")(["pane", "list"])
    assert done.returncode == 127
    assert "not found" in done.stderr


FAKE_HERDR = textwrap.dedent(
    """\
    #!{python}
    import json, os, sys
    args = sys.argv[1:]
    with open(os.environ["FAKE_HERDR_LOG"], "a") as log:
        log.write(json.dumps(args) + "\\n")
    verb = " ".join(args[:2])
    def reply(result):
        print(json.dumps({{"id": "cli:x", "result": result}}))
    if verb == "pane list":
        reply({{"type": "pane_list", "panes": [
            {{"pane_id": "w5:p1", "workspace_id": "w5", "cwd": os.environ["FAKE_HERDR_CWD"]}}]}})
    elif verb == "tab create":
        reply({{"type": "tab_created", "tab": {{"tab_id": "w5:t2"}},
               "root_pane": {{"pane_id": "w5:p7", "workspace_id": "w5"}}}})
    elif verb == "agent start":
        reply({{"type": "agent_started"}})
    else:
        sys.exit(2)
    """
)


def test_cli_spawn_drives_fake_herdr_on_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    setup = make_run(tmp_path, monkeypatch, folder="my repo")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake = bin_dir / "herdr"
    _ = fake.write_text(FAKE_HERDR.format(python=os.sys.executable))
    fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
    log = tmp_path / "herdr.log"
    monkeypatch.setenv("FAKE_HERDR_LOG", str(log))
    monkeypatch.setenv("FAKE_HERDR_CWD", str(setup.repo))
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    assert cli.main(["spawn", "a", "--kind", "codex"], now=NOW) == 0
    out = capsys.readouterr().out
    worktree = setup.repo / ".worktrees" / f"run-{setup.run}-a"
    assert f"worktree {worktree}" in out
    assert "w5:p7" in out
    calls = [json.loads(line) for line in log.read_text().splitlines()]
    assert [" ".join(c[:2]) for c in calls] == [
        "pane list",
        "tab create",
        "agent start",
    ]
    assert f"AGENT_RUNS_REPO={setup.repo}" in calls[1]
    assert calls[2][-2:] == ["--", "--no-daemon"]
    assert worktree.is_dir()


def test_cli_spawn_refusal_exits_1(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _ = make_run(tmp_path, monkeypatch)
    monkeypatch.setenv("PATH", "")  # no herdr, and the refusal comes first anyway
    assert cli.main(["spawn", "f"], now=NOW) == 1
    assert "not done yet" in capsys.readouterr().err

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
from agent_ops import claims, cli, dispatch_batch, handoffs, ledger, paths, units, wake
from agent_ops import message_receipts as msg_rcpt
from agent_ops.commands import CommandResult, make_runner
from agent_ops.declare import parse_short
from agent_ops.integration import (
    IntegrationError,
    ensure_integration,
    integration_branch,
    unit_branch,
    unit_worktree,
)
from agent_ops.runs import create_run
from agent_ops.spawn import (
    SpawnError,
    SpawnPending,
    agent_name,
    command_path,
    describe,
    describe_resume,
    resume,
    spawn,
)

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
    start_code: str = ""  # fail "agent start" with this herdr error code on stdout
    agent_live: bool = True  # whether "agent get" finds the agent
    agent_pane: str = "w2:p9"  # the pane "agent get" reports for it
    read_out: str = ""  # pane text returned by "agent read"
    calls: list[list[str]] = field(default_factory=list[list[str]])

    def _agent_reply(self, verb: str, args: Sequence[str]) -> CommandResult:
        if verb == "agent start" and self.start_code:
            error = {"code": self.start_code, "message": "blocked during startup"}
            return CommandResult(1, json.dumps({"error": error}), "")
        if verb == "agent get":
            if not self.agent_live:
                error = {"code": "agent_not_found", "message": "no such agent"}
                return CommandResult(1, json.dumps({"error": error}), "")
            info = {"name": args[2], "pane_id": self.agent_pane}
            return _reply({"type": "agent_info", "agent": info})
        if verb == "agent read":
            sent = next(
                (call[3] for call in self.calls if call[:2] == ["agent", "prompt"]),
                None,
            )
            if self.read_out:
                return CommandResult(0, f"{sent or ''}\n{self.read_out}", "")
            history = "" if sent is None else f"\u276f {sent}\n"
            return CommandResult(0, f"{history}──────\n\u276f\n──────", "")
        simple = {
            "agent start": _reply({"type": "agent_started"}),
            "agent prompt": _reply({"type": "agent_prompted"}),
            "agent read": CommandResult(0, self.read_out, ""),
            "agent send-keys": _reply({"type": "keys_sent"}),
            "agent wait": _reply({"type": "agent_idle"}),
        }
        return simple.get(verb, CommandResult(2, "", f"unexpected {verb}"))

    def __call__(self, args: Sequence[str]) -> CommandResult:
        self.calls.append(list(args))
        verb = " ".join(args[:2])
        if verb == self.fail:
            return CommandResult(1, "", f"{verb}: refused")
        if verb.startswith("agent "):
            return self._agent_reply(verb, args)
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
        if verb in (
            "workspace report-metadata",
            "pane report-metadata",
            "tab rename",
            "pane rename",
        ):
            return _reply({"type": "metadata_reported"})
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
        "agent-practice-sprawl.toml": GROWTH,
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


_SPAWN_TAB_NAMES = [
    "workspace list",
    "tab create",
    "pane rename",
    "workspace report-metadata",
    "pane report-metadata",
    "agent start",
    "agent read",
    "agent prompt",
]

_CLAUDE_TAB_NAMES = [
    *_SPAWN_TAB_NAMES[:-1],
    "agent read",
    "agent prompt",
    "agent read",
]


def test_spawn_creates_worktree_branch_and_tab_in_matching_workspace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    herdr = FakeHerdr(labels={"w1": "repo", "w2": "repo:ao"})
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
    assert herdr.names() == _CLAUDE_TAB_NAMES
    env = [
        *("--env", f"AGENT_RUNS_RUN_ID={setup.run}"),
        *("--env", "AGENT_RUNS_UNIT=a"),
    ]
    base_tab = [
        *("tab", "create", "--workspace", "w2", "--cwd", str(worktree)),
        *("--label", "repo:ao-a", "--no-focus", *env),
    ]
    assert herdr.calls[1][: len(base_tab)] == base_tab
    assert herdr.calls[2] == ["pane", "rename", "w2:p9", "repo:ao-a"]
    extra_env = herdr.calls[1][len(base_tab) :]
    assert extra_env[0::2] == ["--env", "--env", "--env"]
    assert {item.split("=", 1)[0] for item in extra_env[1::2]} == {
        "TMPDIR",
        "AGENT_QUOTA_TMP_PARENT",
        "AGENT_OPS_TMPDIR",
    }
    assert "managed=agent-ops" in herdr.calls[3]
    assert "project=repo" in herdr.calls[3]
    assert "unit=a" in herdr.calls[4]
    assert "mode=build" in herdr.calls[4]
    assert "tier=T2-build" in herdr.calls[4]
    name = agent_name(setup.run, "a")
    head = ["agent", "start", name, "--kind", "claude", "--pane", "w2:p9"]
    assert herdr.calls[5][:7] == head
    assert {"--dangerously-skip-permissions", "--disallowedTools"} <= set(
        herdr.calls[5]
    )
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
        "model": None,
        "agent": name,
        "pane": "w2:p9",
        "workspace": "w2",
        "worktree": str(worktree),
        "branch": branch,
        "prompted": True,
    }


def test_spawn_sends_the_unit_brief_as_the_first_prompt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    herdr = FakeHerdr(panes=[("w2", str(setup.repo))])
    result = spawn(setup.repo, setup.run, "b", "claude", herdr, GIT, now=NOW)
    prompt = next(call for call in herdr.calls if call[:2] == ["agent", "prompt"])
    assert prompt[:3] == ["agent", "prompt", agent_name(setup.run, "b")]
    assert len(prompt) == 4  # no --wait: spawn does not wait for the agent
    text = prompt[3]
    command = str(command_path())
    assert command.startswith("/")
    assert command_path().is_file()
    for expected in (
        setup.run,
        "unit b (Proofs)",
        "proofs",
        str(result.worktree),
        result.branch,
        "wait-for-cpu",
        f"{command} units done b",
        f"{command} release",
        "WIP",
    ):
        assert expected in text, expected
    assert result.prompt_error == ""


def test_a_brief_that_fails_to_send_is_a_partial_success(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    herdr = FakeHerdr(panes=[("w2", str(setup.repo))], fail="agent prompt")
    result = spawn(setup.repo, setup.run, "a", "claude", herdr, GIT, now=NOW)
    assert "agent prompt failed" in result.prompt_error
    lines = "\n".join(describe(result))
    assert "brief was not sent" in lines
    assert "agent-ops spawn a --resume" in lines
    spawned = [e for e in ledger.read(_folder(setup)) if e.kind == "spawn"]
    assert spawned[0].fields["prompted"] is False


def test_first_worktree_adds_worktrees_to_info_exclude_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    exclude = setup.repo / ".git" / "info" / "exclude"
    _ = exclude.write_text("# git ls-files --others --exclude-from=.git/info/exclude")
    # git init copies the template mode. An executable template becomes 0o755.
    exclude.chmod(0o644)
    herdr = FakeHerdr(panes=[("w2", str(setup.repo))])
    for unit in ("a", "b"):
        _ = spawn(setup.repo, setup.run, unit, "claude", herdr, GIT, now=NOW)
    lines = exclude.read_text().splitlines()
    assert lines.count(".worktrees/") == 1
    assert lines[0].startswith("# git ls-files")
    assert oct(exclude.stat().st_mode & 0o777) == "0o644"


def test_codex_gets_no_daemon(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    setup = make_run(tmp_path, monkeypatch)
    herdr = FakeHerdr(labels={"w2": "repo:ao"})
    _ = spawn(setup.repo, setup.run, "a", "codex", herdr, GIT, now=NOW)
    assert herdr.calls[-3][-3:] == ["--", "--no-daemon", "--yolo"]
    other = FakeHerdr(
        panes=[("w2", str(setup.repo))], read_out="╭───╮\n│ \u276f │\n╰───╯"
    )
    _ = spawn(setup.repo, setup.run, "b", "grok", other, GIT, now=NOW)
    started = next(c for c in other.calls if c[:2] == ["agent", "start"])
    assert "--always-approve" in started
    assert "--deny" not in started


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
    assert pairs[:2] == [f"AGENT_RUNS_RUN_ID={setup.run}", "AGENT_RUNS_UNIT=a"]
    assert {p.split("=", 1)[0] for p in pairs[2:]} == {
        "TMPDIR",
        "AGENT_QUOTA_TMP_PARENT",
        "AGENT_OPS_TMPDIR",
    }
    assert " " in str(setup.repo)
    assert "env" not in tab  # no `env VAR=...` command prefix


def test_new_workspace_when_no_pane_matches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    # Even when an interactive "repo" workspace exists, spawn creates "repo:ao".
    herdr = FakeHerdr(labels={"w1": "repo"})
    result = spawn(setup.repo, setup.run, "a", "claude", herdr, GIT, now=NOW)
    worktree = setup.repo / ".worktrees" / f"run-{setup.run}-a"
    assert herdr.names() == [
        "workspace list",
        "workspace create",
        "tab rename",
        "pane rename",
        "workspace report-metadata",
        "pane report-metadata",
        "agent start",
        "agent read",
        "agent read",
        "agent prompt",
        "agent read",
    ]
    assert herdr.calls[1][:6] == [
        *("workspace", "create", "--cwd", str(worktree), "--label", "repo:ao")
    ]
    assert herdr.calls[2:4] == [
        ["tab", "rename", "wNEW:t9", "repo:ao"],
        ["pane", "rename", "wNEW:p1", "repo:ao"],
    ]
    assert {"--no-focus", "AGENT_RUNS_UNIT=a"} <= set(herdr.calls[1])
    assert (result.workspace, result.pane, result.new_workspace) == (
        "wNEW",
        "wNEW:p1",
        True,
    )
    assert herdr.calls[6][5:7] == ["--pane", "wNEW:p1"]


def test_workspace_create_prefixes_dash_leading_folder_safely(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch, folder="-odd")
    herdr = FakeHerdr()
    _ = spawn(setup.repo, setup.run, "a", "claude", herdr, GIT, now=NOW)
    assert herdr.names()[1] == "workspace create"
    assert "--label" in herdr.calls[1]
    assert "odd:ao" in herdr.calls[1]


def test_workspace_labelled_with_agent_ops_project_wins(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    herdr = FakeHerdr(
        labels={"w1": "scratch", "w2": "repo", "w7": "repo:ao"},
    )
    result = spawn(setup.repo, setup.run, "a", "claude", herdr, GIT, now=NOW)
    assert result.workspace == "w7"
    assert herdr.names() == _CLAUDE_TAB_NAMES


def test_main_checkout_matches_when_the_run_is_in_a_worktree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The units repo may be a linked worktree; workspace matches main checkout name."""
    setup = make_run(tmp_path, monkeypatch)
    linked = setup.repo / ".worktrees" / "feature"
    _ = git(setup.repo, "worktree", "add", "-q", "-b", "feature", str(linked))
    herdr = FakeHerdr(labels={"w3": "repo:ao"})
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


def test_reuses_an_existing_branch_with_no_worktree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    herdr = FakeHerdr(panes=[("w2", str(setup.repo))])
    branch = f"run/{setup.run}/a"
    _ = git(setup.repo, "branch", branch)
    result = spawn(setup.repo, setup.run, "a", "claude", herdr, GIT, now=NOW)
    assert result.branch == branch
    assert git(result.worktree, "rev-parse", "--abbrev-ref", "HEAD") == branch


def test_herdr_down_makes_no_worktree_so_a_retry_works(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    down = FakeHerdr(fail="workspace list")
    with pytest.raises(SpawnError, match="workspace list failed"):
        _ = spawn(setup.repo, setup.run, "a", "claude", down, GIT, now=NOW)
    worktree = setup.repo / ".worktrees" / f"run-{setup.run}-a"
    assert not worktree.exists()
    assert git(setup.repo, "branch", "--list", f"run/{setup.run}/a") == ""
    herdr = FakeHerdr(panes=[("w2", str(setup.repo))])
    result = spawn(setup.repo, setup.run, "a", "claude", herdr, GIT, now=NOW + 1)
    assert result.worktree == worktree


def test_blocked_unit_respawns_into_its_worktree_and_branch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """After `units unblock`, a new worker picks up the old branch and its
    commits: from the old worktree, or from the branch alone when the owner
    removed the worktree."""
    setup = make_run(tmp_path, monkeypatch)
    first = spawn(
        setup.repo, setup.run, "a", "claude", FakeHerdr(panes=[("w2", "/x")]), GIT,
        now=NOW,
    )  # fmt: skip
    _ = (first.worktree / "src" / "core" / "b.py").write_text("b\n")
    _ = git(first.worktree, "add", "-A")
    _ = git(first.worktree, "commit", "-q", "-m", "work")
    work = git(first.worktree, "rev-parse", "HEAD")
    got = claims.claim(
        setup.repo, setup.run, "a", "s1", str(first.worktree), first.branch, NOW + 1,
        base=git(setup.repo, "rev-parse", "HEAD"),
    )  # fmt: skip
    assert not isinstance(got, str)
    assert units.set_status(setup.repo, setup.run, "a", "blocked")
    later = NOW + 1300  # s1's claim has lapsed
    with pytest.raises(SpawnError, match="blocked"):
        _ = spawn(setup.repo, setup.run, "a", "claude", FakeHerdr(), GIT, now=later)
    assert units.unblock(setup.repo, setup.run, "a", "s9", later)
    again = spawn(
        setup.repo, setup.run, "a", "codex", FakeHerdr(panes=[("w2", "/x")]), GIT,
        now=later,
    )  # fmt: skip
    assert (again.worktree, again.branch) == (first.worktree, first.branch)
    assert git(again.worktree, "rev-parse", "HEAD") == work
    _ = git(setup.repo, "worktree", "remove", "--force", str(first.worktree))
    third = spawn(
        setup.repo, setup.run, "a", "claude", FakeHerdr(panes=[("w2", "/x")]), GIT,
        now=later + 1300,
    )  # fmt: skip
    assert git(third.worktree, "rev-parse", "HEAD") == work


def test_a_second_spawn_of_the_same_unit_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    herdr = FakeHerdr(panes=[("w2", str(setup.repo))])
    _ = spawn(setup.repo, setup.run, "a", "claude", herdr, GIT, now=NOW)
    with pytest.raises(SpawnPending, match="has not claimed it yet") as caught:
        _ = spawn(setup.repo, setup.run, "a", "claude", herdr, GIT, now=NOW + 60)
    assert isinstance(caught.value, SpawnError)


def test_batch_spawn_logs_pending_separately_from_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    herdr = FakeHerdr(panes=[("w2", str(setup.repo))])
    _ = spawn(setup.repo, setup.run, "a", "claude", herdr, GIT, now=NOW)
    loaded = units.load_units(setup.repo, setup.run)
    assert loaded is not None
    bs, bad = dispatch_batch.BatchSpawn, FakeHerdr(fail="workspace list")
    reqs = [
        bs(setup.repo, setup.run, [u], 1, NOW + 60, False, None, h, GIT)
        for u, h in ((loaded.units[0], herdr), (loaded.units[1], bad))
    ]
    assert [dispatch_batch.spawn_ready(req) for req in reqs] == [(), ()]
    events = [json.loads(ln) for ln in paths.events_file().read_text().splitlines()]
    assert [
        (e["kind"], e.get("unit"))
        for e in events
        if e["kind"].startswith("tick-spawn-")
    ] == [("tick-spawn-pending", "a"), ("tick-spawn-failed", "b")]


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
    again = FakeHerdr(labels={"w2": "repo:ao"})
    result = spawn(setup.repo, setup.run, "a", "codex", again, GIT, now=NOW + 5)
    assert result.reused_worktree
    assert again.names() == _SPAWN_TAB_NAMES
    # A claim on the same unit in another worktree does not count as the same claim.
    other = tmp_path / "elsewhere"
    _ = git(setup.repo, "worktree", "add", "-q", "-b", "other", str(other))
    _ = claims.release(setup.repo, setup.run, "a", "s1", NOW + 6)
    held = claims.claim(
        setup.repo, setup.run, "a", "s2", str(other), "other", NOW + 7, base=base
    )
    assert not isinstance(held, str)
    with pytest.raises(SpawnError, match="another session holds it"):
        _ = spawn(setup.repo, setup.run, "a", "claude", again, GIT, now=NOW + 8)


def test_refuses_when_no_claimable_unit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    herdr = FakeHerdr(panes=[("w2", str(setup.repo))])
    with pytest.raises(SpawnError, match="not merged into the integration branch yet"):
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
    herdr = FakeHerdr(labels={"w2": "repo:ao"}, fail="agent start")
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


def test_agent_not_ready_is_a_recorded_spawn_waiting_on_a_startup_prompt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    herdr = FakeHerdr(labels={"w2": "repo:ao"}, start_code="agent_not_ready")
    result = spawn(setup.repo, setup.run, "a", "codex", herdr, GIT, now=NOW)
    assert result.waiting_on_prompt
    assert herdr.names()[:3] == ["workspace list", "tab create", "pane rename"]
    assert herdr.names()[3:] == [
        "workspace report-metadata",
        "pane report-metadata",
        "agent start",
        "agent read",
        "agent read",
    ]
    entries = [e for e in ledger.read(_folder(setup)) if e.kind == "spawn"]
    assert len(entries) == 1
    assert entries[0].fields["prompted"] is False
    assert entries[0].fields["pane"] == "w2:p9"
    assert entries[0].fields["agent"] == agent_name(setup.run, "a")
    text = "\n".join(describe(result))
    assert "w2:p9" in text
    assert "startup prompt" in text
    assert "agent-ops spawn a --resume" in text


def test_cli_agent_not_ready_exits_0_and_says_how_to_resume(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    herdr = FakeHerdr(panes=[("w2", str(setup.repo))], start_code="agent_not_ready")
    monkeypatch.setattr(cli, "make_runner", lambda _p: herdr if _p == "herdr" else GIT)
    assert cli.main(["spawn", "a", "--kind", "codex"], now=NOW) == 0
    assert "agent-ops spawn a --resume" in capsys.readouterr().out


def test_resume_sends_the_brief_to_the_recorded_agent_and_makes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    first = FakeHerdr(labels={"w2": "repo:ao"}, start_code="agent_not_ready")
    started = spawn(setup.repo, setup.run, "a", "codex", first, GIT, now=NOW)
    before = (git(setup.repo, "branch", "--list"), git(setup.repo, "worktree", "list"))
    herdr = FakeHerdr()
    done = resume((setup.repo, setup.run, "a"), herdr, now=NOW + 60)
    assert ["agent", "get", started.agent] in herdr.calls
    assert not any(c[:2] == ["agent", "prompt"] for c in herdr.calls)
    (r,) = msg_rcpt.list_receipts()
    got = (r.target, r.delivery_mode, done.prompt_error)
    assert got == (started.agent, "idle-only", "")
    assert ("unit a (Core)" in r.body, str(started.worktree) in r.body) == (True, True)
    assert not handoffs.list_handoffs(f"agent:{started.agent}", inbox=True)
    after = (git(setup.repo, "branch", "--list"), git(setup.repo, "worktree", "list"))
    assert after == before
    (resumed,) = [e for e in ledger.read(_folder(setup)) if e.kind == "spawn-resumed"]
    assert (resumed.fields["prompted"], resumed.fields["unit"]) == (True, "a")
    assert "brief was queued" in "\n".join(describe_resume(done))


def test_resume_records_a_brief_that_fails_to_send(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    _ = spawn(
        setup.repo,
        setup.run,
        "a",
        "codex",
        FakeHerdr(labels={"w2": "repo:ao"}, start_code="agent_not_ready"),
        GIT,
        now=NOW,
    )
    monkeypatch.setattr(
        wake,
        "send_worker_message",
        lambda *args, **kwargs: wake.WakeResult(
            "failed", "worker", detail="inbox unavailable"
        ),
    )
    herdr = FakeHerdr()
    done = resume((setup.repo, setup.run, "a"), herdr, now=NOW + 60)
    assert "inbox unavailable" in done.prompt_error
    resumed = [e for e in ledger.read(_folder(setup)) if e.kind == "spawn-resumed"]
    assert resumed[0].fields["prompted"] is False


def test_resume_without_a_spawn_entry_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    herdr = FakeHerdr()
    with pytest.raises(SpawnError, match="no spawn"):
        _ = resume((setup.repo, setup.run, "a"), herdr, now=NOW)
    assert herdr.calls == []


def test_resume_refuses_when_the_agent_is_not_live(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    _ = spawn(
        setup.repo,
        setup.run,
        "a",
        "codex",
        FakeHerdr(labels={"w2": "repo:ao"}, start_code="agent_not_ready"),
        GIT,
        now=NOW,
    )
    herdr = FakeHerdr(agent_live=False)
    with pytest.raises(SpawnError, match="not live"):
        _ = resume((setup.repo, setup.run, "a"), herdr, now=NOW + 60)
    assert herdr.names() == ["agent get"]
    assert [e for e in ledger.read(_folder(setup)) if e.kind == "spawn-resumed"] == []


def _waiting_spawn(setup: Setup) -> None:
    _ = spawn(
        setup.repo,
        setup.run,
        "a",
        "codex",
        FakeHerdr(labels={"w2": "repo:ao"}, start_code="agent_not_ready"),
        GIT,
        now=NOW,
    )


def _resumed(setup: Setup) -> list[ledger.Entry]:
    return [e for e in ledger.read(_folder(setup)) if e.kind == "spawn-resumed"]


def test_resume_refuses_an_agent_in_another_pane(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    _waiting_spawn(setup)
    herdr = FakeHerdr(agent_pane="w7:p1")
    with pytest.raises(SpawnError, match="pane"):
        _ = resume((setup.repo, setup.run, "a"), herdr, now=NOW + 60)
    assert herdr.names() == ["agent get"]
    assert _resumed(setup) == []


def test_resume_refuses_when_a_live_claim_holds_the_unit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    _waiting_spawn(setup)
    worktree = unit_worktree(setup.repo, setup.run, "a")
    got = claims.claim(
        setup.repo, setup.run, "a", "s1", str(worktree), unit_branch(setup.run, "a"),
        NOW + 30, base=git(setup.repo, "rev-parse", "HEAD"),
    )  # fmt: skip
    assert not isinstance(got, str)
    herdr = FakeHerdr()
    with pytest.raises(SpawnError, match="another session"):
        _ = resume((setup.repo, setup.run, "a"), herdr, now=NOW + 60)
    assert herdr.calls == []
    assert _resumed(setup) == []


def test_resume_refuses_a_blocked_unit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    _waiting_spawn(setup)
    assert units.set_status(setup.repo, setup.run, "a", "blocked")
    herdr = FakeHerdr()
    with pytest.raises(SpawnError, match="blocked"):
        _ = resume((setup.repo, setup.run, "a"), herdr, now=NOW + 60)
    assert herdr.calls == []


def test_resume_does_not_send_the_brief_twice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    _waiting_spawn(setup)
    _ = resume((setup.repo, setup.run, "a"), FakeHerdr(), now=NOW + 60)
    herdr = FakeHerdr()
    with pytest.raises(SpawnError, match="already"):
        _ = resume((setup.repo, setup.run, "a"), herdr, now=NOW + 120)
    assert herdr.calls == []
    assert len(_resumed(setup)) == 1


def test_resume_refuses_after_a_spawn_that_sent_the_brief(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    _ = spawn(
        setup.repo, setup.run, "a", "codex",
        FakeHerdr(panes=[("w2", str(setup.repo))]), GIT, now=NOW,
    )  # fmt: skip
    herdr = FakeHerdr()
    with pytest.raises(SpawnError, match="already"):
        _ = resume((setup.repo, setup.run, "a"), herdr, now=NOW + 60)
    assert herdr.calls == []


def test_a_resume_counts_as_a_spawn_time_for_the_pending_wait(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    _waiting_spawn(setup)
    _ = resume(
        (setup.repo, setup.run, "a"), FakeHerdr(fail="agent prompt"), now=NOW + 1000
    )
    later = NOW + 1300  # past the spawn's lease, inside the resume's
    with pytest.raises(SpawnError, match="has not claimed"):
        _ = spawn(setup.repo, setup.run, "a", "codex", FakeHerdr(), GIT, now=later)


def test_another_start_error_code_keeps_the_partial_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    herdr = FakeHerdr(panes=[("w2", str(setup.repo))], start_code="agent_exists")
    with pytest.raises(SpawnError, match="Nothing was removed"):
        _ = spawn(setup.repo, setup.run, "a", "codex", herdr, GIT, now=NOW)
    assert [e for e in ledger.read(_folder(setup)) if e.kind == "spawn"] == []


def test_tab_create_failure_reports_the_worktree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    herdr = FakeHerdr(labels={"w2": "repo:ao"}, fail="tab create")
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
    if verb == "workspace list":
        reply({{"type": "workspace_list", "workspaces": [
            {{"workspace_id": "w5", "label": "my repo:ao"}}]}})
    elif verb == "tab create":
        reply({{"type": "tab_created", "tab": {{"tab_id": "w5:t2"}},
               "root_pane": {{"pane_id": "w5:p7", "workspace_id": "w5"}}}})
    elif verb in ("workspace report-metadata", "pane report-metadata", "tab rename", "pane rename"):
        reply({{"type": "metadata_reported"}})
    elif verb == "agent start":
        reply({{"type": "agent_started"}})
    elif verb == "agent prompt":
        reply({{"type": "agent_prompted"}})
    elif verb == "agent read":
        print("")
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
    assert [" ".join(c[:2]) for c in calls] == _SPAWN_TAB_NAMES
    assert not any("AGENT_RUNS_REPO" in arg for arg in calls[1])
    assert calls[5][calls[5].index("--") :] == [
        "--",
        "--no-daemon",
        "--yolo",
        "-c",
        "model_reasoning_effort=medium",
        "-m",
        "gpt-6.2-sol",
    ]
    assert worktree.is_dir()


def test_cli_spawn_refusal_exits_1(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _ = make_run(tmp_path, monkeypatch)
    monkeypatch.setenv("PATH", "")  # no herdr, and the refusal comes first anyway
    assert cli.main(["spawn", "f"], now=NOW) == 1
    assert "not merged into the integration branch yet" in capsys.readouterr().err


def test_cli_auto_spawn_reports_override_blocker(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from agent_ops import quota_select

    _ = make_run(tmp_path, monkeypatch)

    def unavailable(_role: str) -> None:
        raise quota_select.OverrideError("override store is unavailable")

    monkeypatch.setattr(quota_select, "active_override", unavailable)
    assert cli.main(["spawn", "a"], now=NOW) == 1
    assert "override store is unavailable" in capsys.readouterr().err
    assert not any((tmp_path / "repo").glob(".worktrees/*"))

"""Tests for the hook's binding paths, adoption, logging and housekeeping."""

from __future__ import annotations

import fcntl
import json
import os
import subprocess
import time
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, cast

import pytest
from agent_ops import gitrun, hook, hook_binding, paths, progress, prompts
from agent_ops.declare import Run, describe, parse_short
from agent_ops.hosts import HookInput, Host, read_only_command
from agent_ops.notify import undeclared_report
from agent_ops.runs import (
    bind_pending,
    bind_session,
    claim_pending,
    create_run,
    locked_run,
    locked_session,
    resolve_session,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Sequence

FIXTURES = Path(__file__).parent / "fixtures"
NOW = 1_800_000_000.0
CLAUDE = "00000000-0000-4000-8000-000000000001"
GROK = "00000000-0000-7000-8000-00000000001a"
GROK_CHILD = "00000000-0000-7000-8000-000000000022"
Payload = dict[str, object]


@pytest.fixture(autouse=True)
def state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setattr(hook, "progress_stamp", lambda _run, _repos: (0.0, ""))
    return tmp_path / "state"


def send(
    name: str,
    cwd: Path,
    *,
    environ: dict[str, str] | None = None,
    at: float = NOW + 1,
    change: Callable[[Payload], None] | None = None,
) -> str:
    data = cast("dict[str, object]", json.loads((FIXTURES / name).read_text()))
    payload = cast("Payload", data["payload"])
    payload["cwd"] = str(cwd)
    if change is not None:
        change(payload)
    host = cast("Host", data["host"])
    return hook.handle(
        host,
        str(data["event"]),
        payload,
        environ=environ or {},
        now=at,
        runner=lambda _command: None,
    )


def kinds() -> list[str]:
    path = paths.events_file()
    if not path.exists():
        return []
    return [str(json.loads(line)["kind"]) for line in path.read_text().splitlines()]


def would(rule: str) -> list[dict[str, object]]:
    path = paths.events_file()
    lines = path.read_text().splitlines() if path.exists() else []
    found = [cast("dict[str, object]", json.loads(line)) for line in lines]
    return [e for e in found if e["kind"] == "would-pause" and e["rule"] == rule]


def new_run(text: str = "8h job") -> Run:
    run = parse_short(text, NOW)
    create_run(run)
    return run


def bound(session_id: str) -> str | None:
    if not paths.session_file(session_id).exists():
        return None
    with locked_session(session_id) as session:
        return session.run_id


def _leader_tool(
    tmp_path: Path,
    env: dict[str, str],
    tool: str,
    *,
    host: Host = "claude",
    **inputs: str,
) -> str:
    payload: dict[str, object] = {"session_id": "leader", "cwd": str(tmp_path)}
    payload.update(tool_name=tool, tool_input=inputs)
    return hook.handle(host, "PreToolUse", payload, environ=env, now=2)


@pytest.mark.parametrize("override_state", [False, True])
def test_oversee_shell_can_write_only_its_rotation_handoff(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, override_state: bool
) -> None:
    env = {"AGENT_RUNS_MODE": "route"}
    if override_state:
        state = str(tmp_path / "alternate state")
        env["AGENT_OPS_STATE_DIR"] = state
        monkeypatch.setenv("AGENT_OPS_STATE_DIR", state)
    own = prompts.handoff_path("oversee")
    repo = tmp_path / "repo"
    for path in (own, own.with_name("handoff-ovr-pd.md"), repo / "prompts" / own.name):
        command = f"cat > '{path}' <<'HANDOFF'\n# Rotation note\nHANDOFF"
        reply = _leader_tool(tmp_path, env, "Bash", host="codex", command=command)
        assert (reply == "") is (path == own)
        patch = f"*** Begin Patch\n*** Add File: {path}\n+Rotation note\n*** End Patch"
        reply = _leader_tool(tmp_path, env, "apply_patch", host="codex", patch=patch)
        assert (reply == "") is (path == own)

    for command in (
        f"set -e\nrotation_path='{own}'\n"
        'rotation_tmp=$(mktemp "${rotation_path}.XXXXXX")\n'
        'printf "%s" "rotation note" > "$rotation_tmp"\n'
        'mv -f -- "$rotation_tmp" "$rotation_path"',
        f"cat > '{own}' <<'HANDOFF'\n# Rotation note\nHANDOFF\n"
        f"mv '{own}' '{repo / own.name}'",
    ):
        reply = _leader_tool(tmp_path, env, "Bash", host="codex", command=command)
        assert "mutating git/file shell commands" in reply


@pytest.mark.parametrize("bound", [False, True])
@pytest.mark.parametrize(
    ("host", "writer"),
    [
        ("claude", "Write"),
        ("claude", "Bash"),
        ("codex", "apply_patch"),
        ("codex", "Bash"),
    ],
)
def test_leader_can_write_only_its_handoff(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    bound: bool,
    host: Host,
    writer: str,
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    paths.config_file().parent.mkdir(parents=True, exist_ok=True)
    paths.config_file().write_text('[divisions.public-domain]\nshort = "pd"\n')
    env = {
        "AGENT_RUNS_MODE": "route",
        "AGENT_OPS_DIVISION": "public-domain",
    }
    if bound:
        run = parse_short("8h route", 1)
        run.units_repo = str(tmp_path)
        create_run(run)
        env["AGENT_RUNS_RUN_ID"] = run.id
    prompts = paths.state_dir() / "prompts"
    own = prompts / "handoff-ovr-pd.md"
    repo = tmp_path / "repo"
    source = repo / "src" / "main.py"
    for path in (
        own,
        prompts / "handoff-ovr-ap.md",
        source,
        repo / "prompts" / own.name,
    ):
        if writer == "Write":
            reply = _leader_tool(tmp_path, env, writer, file_path=str(path))
        elif writer == "Bash":
            reply = _leader_tool(
                tmp_path,
                env,
                writer,
                host=host,
                command=f"cat > '{path}' <<'HANDOFF'\nrotation note\nHANDOFF",
            )
        else:
            patch = f"*** Begin Patch\n*** Add File: {path}\n+handoff\n*** End Patch"
            reply = _leader_tool(tmp_path, env, writer, host="codex", patch=patch)
        assert (reply == "") is (path == own), (path, reply)


def post_output(command: str, stdout: str) -> Callable[[Payload], None]:
    def change(payload: Payload) -> None:
        payload["tool_input"] = {"command": command}
        payload["tool_response"] = {"stdout": stdout, "stderr": ""}
        payload.pop("agent_id", None)
        payload.pop("agent_type", None)

    return change


def test_create_run_saves_without_a_reset_event() -> None:
    run = new_run()
    with locked_run(run.id) as saved:
        assert saved.goal == "job"
    assert "state-reset" not in kinds()


def test_env_run_id_binds(tmp_path: Path) -> None:
    run = new_run()
    send("claude-pre-bash.json", tmp_path, environ={"AGENT_RUNS_RUN_ID": run.id})
    assert bound(CLAUDE) == run.id
    with locked_run(run.id) as saved:
        assert saved.sessions == [CLAUDE]


def test_agent_ops_start_output_binds_the_session(tmp_path: Path) -> None:
    send("claude-pre-bash.json", tmp_path)
    run = new_run()
    printed = f"{describe(run)}\nexport AGENT_RUNS_RUN_ID={run.id}\n"
    send(
        "claude-post-bash.json",
        tmp_path,
        change=post_output("agent-ops start 8h job", printed),
    )
    assert bound(CLAUDE) == run.id


def test_command_local_units_init_output_binds_the_session(tmp_path: Path) -> None:
    run = new_run()
    command = f"AGENT_RUNS_RUN_ID={run.id} /tools/agent-ops units init docs/plan.md"
    send(
        "claude-post-bash.json",
        tmp_path,
        change=post_output(command, f"Run {run.id}: 2 units from docs/plan.md."),
    )
    assert bound(CLAUDE) == run.id


def test_start_binding_loses_to_a_session_that_bound_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    send("claude-pre-bash.json", tmp_path)
    run = new_run()
    printed = f"{describe(run)}\n"

    def racing(call: HookInput, _now: float) -> str | None:
        if call.name != "PostToolUse":
            return None
        with locked_run(run.id) as saved:  # another session bound it first
            if "other-session" not in saved.sessions:
                saved.sessions.append("other-session")
        return run.id

    monkeypatch.setattr(hook_binding, "started_run", racing)
    send(
        "claude-post-bash.json",
        tmp_path,
        change=post_output("agent-ops start 8h job", printed),
    )
    assert bound(CLAUDE) is None
    with locked_run(run.id) as saved:
        assert saved.sessions == ["other-session"]


GATE = "ruff check ."
GATE_FAILURE = "Error: E501 line too long"


def fail_gate(cwd: Path, at: float, *, error: str = GATE_FAILURE) -> None:
    def change(payload: Payload) -> None:
        payload["tool_input"] = {"command": GATE}
        payload["error"] = error

    send("claude-post-failure-bash.json", cwd, at=at, change=change)


def streak(session_id: str) -> list[str]:
    with locked_session(session_id) as session:
        return list(session.gate_signatures)


def enforce_gate_repeat(tmp_path: Path) -> None:
    folder = tmp_path / "config" / "agent-ops"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "config.toml").write_text('[rules]\ngate-repeat = "enforce"\n')


def test_gate_failures_before_declaring_a_run_do_not_count_toward_it(
    tmp_path: Path,
) -> None:
    enforce_gate_repeat(tmp_path)
    for i in range(3):
        fail_gate(tmp_path, NOW + i)
    assert len(streak(CLAUDE)) == 3
    run = new_run()
    send(
        "claude-post-bash.json",
        tmp_path,
        at=NOW + 10,
        change=post_output("agent-ops start 8h job", f"{describe(run)}\n"),
    )
    assert bound(CLAUDE) == run.id
    assert streak(CLAUDE) == []
    fail_gate(tmp_path, NOW + 11)
    with locked_session(CLAUDE) as session:
        assert session.paused_reason is None
    fail_gate(tmp_path, NOW + 12)
    fail_gate(tmp_path, NOW + 13)
    with locked_session(CLAUDE) as session:
        assert session.paused_reason is not None
        assert "same gate failure" in session.paused_reason


def test_a_session_bound_by_the_pending_claim_starts_with_no_streak(
    tmp_path: Path,
) -> None:
    run = new_run()
    bind_pending(run, str(tmp_path), "tok", now=NOW)
    assert claim_pending(CLAUDE, str(tmp_path), NOW + 5) == run.id
    assert streak(CLAUDE) == []
    # a streak left on a session is cleared by the exclusive bind a claim makes
    other = new_run()
    with locked_session(CLAUDE) as session:
        session.gate_signatures = ["a", "a"]
    assert bind_session(CLAUDE, other.id, exclusive=True)
    assert streak(CLAUDE) == []


def test_binding_again_to_the_same_run_keeps_the_streak(tmp_path: Path) -> None:
    run = new_run()
    send("claude-pre-bash.json", tmp_path, environ={"AGENT_RUNS_RUN_ID": run.id})
    fail_gate(tmp_path, NOW + 2)
    fail_gate(tmp_path, NOW + 3)
    before = streak(CLAUDE)
    assert len(before) == 2
    assert bind_session(CLAUDE, run.id)
    assert streak(CLAUDE) == before
    send(
        "claude-pre-bash.json",
        tmp_path,
        at=NOW + 4,
        environ={"AGENT_RUNS_RUN_ID": run.id},
    )
    assert streak(CLAUDE) == before


def test_pending_run_claimed_by_a_new_session(tmp_path: Path) -> None:
    run = new_run()
    bind_pending(run, str(tmp_path), "tok", now=NOW)
    send("claude-session-start.json", tmp_path, at=NOW + 5)
    send("claude-pre-bash.json", tmp_path, at=NOW + 6)
    assert bound(CLAUDE) == run.id


def test_env_hours_declares_a_headless_run(tmp_path: Path) -> None:
    send("claude-pre-bash.json", tmp_path, environ={"AGENT_RUNS_HOURS": "3"})
    run_id = bound(CLAUDE)
    assert run_id is not None
    with locked_run(run_id) as run:
        assert (run.source, run.hours, run.deadline) == ("env", 3.0, NOW + 1 + 3 * 3600)


def test_loop_tool_adopts_and_each_wake_renews(tmp_path: Path) -> None:
    send("claude-pre-schedule-wakeup.json", tmp_path)
    run_id = bound(CLAUDE)
    assert run_id is not None
    with locked_run(run_id) as run:
        assert run.source == "loop"
        assert run.deadline == NOW + 1 + 12 * 3600
    send("claude-pre-schedule-wakeup.json", tmp_path, at=NOW + 7200)
    with locked_run(run_id) as run:
        assert run.deadline == NOW + 7200 + 12 * 3600


def test_grok_child_counts_against_its_parent(tmp_path: Path) -> None:
    send("grok-subagent-start.json", tmp_path)
    assert resolve_session(GROK_CHILD) == GROK
    send("grok-subagent-pre-shell.json", tmp_path)
    send("grok-subagent-prompt.json", tmp_path)
    assert not paths.session_file(GROK_CHILD).exists()
    with locked_session(GROK) as parent:
        assert parent.tool_in_turn
        assert parent.last_owner_prompt is None


def test_grok_shutdown_stop_is_not_a_turn_end(tmp_path: Path) -> None:
    send("grok-pre-shell.json", tmp_path)

    def shutdown(payload: Payload) -> None:
        payload["reason"] = "shutdown"

    for i in range(4):
        send("grok-stop.json", tmp_path, at=NOW + 2 + i, change=shutdown)
    with locked_session(GROK) as session:
        assert session.turns_without_tool == 0


def test_codex_continuation_turn_is_logged_once(tmp_path: Path) -> None:
    send("codex-prompt-owner.json", tmp_path)
    send("codex-pre-bash.json", tmp_path)
    send("codex-subagent-pre-bash.json", tmp_path)
    assert "goal-continuation" not in kinds()
    send("codex-goal-continuation-pre-bash.json", tmp_path)
    send("codex-pre-update-goal.json", tmp_path)
    assert kinds().count("goal-continuation") == 1


def finished(cwd: Path, at: float, command: str = "echo from-sub") -> None:
    """One main-agent Bash call that ran and printed ``same``."""
    send("claude-post-bash.json", cwd, at=at, change=post_output(command, "same"))


def test_would_pause_logged_once_until_cleared(tmp_path: Path) -> None:
    for i in range(6):
        finished(tmp_path, NOW + i)
    assert len(would("repeat-call")) == 1
    entry = would("repeat-call")[0]
    assert entry["session"] == CLAUDE
    finished(tmp_path, NOW + 10, "echo other")
    for i in range(4):
        finished(tmp_path, NOW + 20 + i)
    assert len(would("repeat-call")) == 2
    with locked_session(CLAUDE) as session:
        assert session.paused_reason is None  # observe mode never pauses


def test_session_start_removes_week_old_state(tmp_path: Path) -> None:
    root = paths.state_dir()
    old = time.time() - 8 * 86400
    stale: list[Path] = []
    for folder, name in (
        ("sessions", "gone.json"),
        ("sessions", "gone.json.lock"),
        ("pending", "p.json"),
        ("children", "c.json"),
        ("newcomers", "n.json"),
    ):
        path = root / folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{}")
        os.utime(path, (old, old))
        stale.append(path)
    fresh = root / "sessions" / "kept.json"
    fresh.write_text("{}")
    os.utime(fresh, (time.time() - 3600, time.time() - 3600))
    send("claude-session-start.json", tmp_path, at=NOW)
    assert [p.exists() for p in stale] == [False] * len(stale)
    assert fresh.exists()


def test_session_start_rate_limits_sweep_until_stale_or_forced(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = paths.state_dir()
    old = time.time() - 8 * 86400
    send("claude-session-start.json", tmp_path, at=NOW)
    stamp = root / hook.SWEEP_STAMP
    assert stamp.is_file()
    later = root / "sessions" / "later.json"
    later.parent.mkdir(parents=True, exist_ok=True)
    later.write_text("{}")
    os.utime(later, (old, old))
    send("claude-session-start.json", tmp_path, at=NOW + 1)
    assert later.exists()
    stale_stamp = time.time() - hook.SWEEP_INTERVAL_SECONDS - 60
    os.utime(stamp, (stale_stamp, stale_stamp))
    send("claude-session-start.json", tmp_path, at=NOW + 2)
    assert not later.exists()
    forced = root / "sessions" / "forced.json"
    forced.write_text("{}")
    os.utime(forced, (old, old))
    monkeypatch.setenv(hook.SWEEP_FORCE_ENV, "1")
    send("claude-session-start.json", tmp_path, at=NOW + 3)
    assert not forced.exists()


def test_progress_stamp_only_after_work_and_at_most_every_30s(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[Sequence[str]] = []

    def stamp(_run: Run, repos: Sequence[str]) -> tuple[float, str]:
        calls.append(list(repos))
        return 0.0, "fp"

    monkeypatch.setattr(hook, "progress_stamp", stamp)
    (tmp_path / ".git").mkdir()
    run = new_run()
    env = {"AGENT_RUNS_RUN_ID": run.id}
    send("claude-pre-bash.json", tmp_path, environ=env, at=NOW + 1)
    assert len(calls) == 1  # the baseline when the session joins the run
    send("claude-post-bash.json", tmp_path, environ=env, at=NOW + 2)
    send("claude-pre-bash.json", tmp_path, environ=env, at=NOW + 40)
    assert len(calls) == 1  # within 30 s, and a PreToolUse never stamps
    send("claude-post-bash.json", tmp_path, environ=env, at=NOW + 41)
    send("claude-stop.json", tmp_path, environ=env, at=NOW + 80)
    assert len(calls) == 3
    assert calls[-1] == [str(tmp_path)]
    with locked_run(run.id) as saved:
        assert saved.repos == [str(tmp_path)]


def _git(cwd: Path, *args: str, at: float = NOW) -> str:
    stamp = f"@{int(at)} +0000"
    env = {
        **os.environ,
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_AUTHOR_NAME": "T",
        "GIT_AUTHOR_EMAIL": "t@example.invalid",
        "GIT_COMMITTER_NAME": "T",
        "GIT_COMMITTER_EMAIL": "t@example.invalid",
        "GIT_AUTHOR_DATE": stamp,
        "GIT_COMMITTER_DATE": stamp,
    }
    done = subprocess.run(
        ["git", "-C", str(cwd), *args],
        check=True,
        capture_output=True,
        text=True,
        env=env,
    )
    return done.stdout.strip()


def _repo_with_worktree(tmp_path: Path) -> tuple[Path, Path]:
    main = tmp_path / "main"
    main.mkdir()
    _ = _git(main, "init", "-q", "-b", "main")
    _ = (main / "a.py").write_text("a = 1\n")
    _ = _git(main, "add", "-A")
    _ = _git(main, "commit", "-q", "-m", "a")
    tree = tmp_path / "wt"
    _ = _git(main, "worktree", "add", "-q", "-b", "unit", str(tree))
    return main, tree


def test_progress_keeps_one_repo_per_git_common_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A run's worktrees share one git common dir; one entry covers them,
    so a parallel run does not run one git log per worktree."""
    calls: list[list[str]] = []

    def stamp(_run: Run, repos: Sequence[str]) -> tuple[float, str]:
        calls.append(list(repos))
        return 0.0, "fp"

    monkeypatch.setattr(hook, "progress_stamp", stamp)
    main, tree = _repo_with_worktree(tmp_path)
    run = new_run()
    env = {"AGENT_RUNS_RUN_ID": run.id}
    send("claude-post-bash.json", main, environ=env, at=NOW + 1)
    send("claude-post-bash.json", tree, environ=env, at=NOW + 2)
    change = {"session_id": "00000000-0000-4000-8000-000000000029"}
    send("claude-post-bash.json", tree, environ=env, at=NOW + 3,
         change=lambda payload: payload.update(change))  # fmt: skip
    with locked_run(run.id) as saved:
        assert saved is not None
        assert saved.repos == [str(main)]
    assert all(repos == [str(main)] for repos in calls)


def test_progress_stamp_runs_before_the_session_and_run_locks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = new_run()
    (tmp_path / ".git").mkdir()
    session = "00000000-0000-4000-8000-000000000001"
    locks = [
        paths.run_dir(run.id) / "run.json.lock",
        paths.session_file(session).with_name(f"{session}.json.lock"),
    ]
    held: list[str] = []
    calls: list[str] = []

    def stamp(_run: Run, _repos: Sequence[str]) -> tuple[float, str]:
        calls.append("stamp")
        for lock in locks:
            if not lock.exists():
                continue
            fd = os.open(lock, os.O_RDWR)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                held.append(lock.name)
            finally:
                os.close(fd)
        return 0.0, "fp"

    monkeypatch.setattr(hook, "progress_stamp", stamp)
    env = {"AGENT_RUNS_RUN_ID": run.id}
    send("claude-post-bash.json", tmp_path, environ=env, at=NOW + 1,
         change=lambda payload: payload.update(session_id=session))  # fmt: skip
    send("claude-post-bash.json", tmp_path, environ=env, at=NOW + 40,
         change=lambda payload: payload.update(session_id=session))  # fmt: skip
    assert calls == ["stamp", "stamp"]
    assert held == []


def _commit_on(tree: Path, name: str, at: float) -> None:
    _ = (tree / name).write_text(f"{name[0]} = 1\n")
    _ = _git(tree, "add", "-A")
    _ = _git(tree, "commit", "-q", "-m", name, at=at)


def _branch_worktree(main: Path, tmp_path: Path, branch: str) -> Path:
    tree = tmp_path / branch.replace("/", "-")
    _ = _git(main, "worktree", "add", "-q", "-b", branch, str(tree))
    return tree


def test_progress_git_shares_the_hook_budget(tmp_path: Path) -> None:
    main, _tree = _repo_with_worktree(tmp_path)
    run = new_run()
    with gitrun.budget(0.0):
        assert progress._newest_code_commit(str(main), run) is None


def test_progress_ignores_an_unrelated_branch_without_units(tmp_path: Path) -> None:
    main, tree = _repo_with_worktree(tmp_path)
    _commit_on(tree, "b.py", NOW + 500)
    run = new_run()
    assert progress._newest_code_commit(str(main), run) != NOW + 500


def test_progress_ignores_an_unrelated_branch_with_units(tmp_path: Path) -> None:
    main, tree = _repo_with_worktree(tmp_path)
    _commit_on(tree, "b.py", NOW + 500)
    run = replace(new_run(), units_repo=str(main))
    assert progress._newest_code_commit(str(main), run) != NOW + 500


def test_progress_counts_the_runs_own_unit_branch(tmp_path: Path) -> None:
    main, _tree = _repo_with_worktree(tmp_path)
    run = replace(new_run(), units_repo=str(main))
    tree = _branch_worktree(main, tmp_path, f"run/{run.id}/u1")
    _commit_on(tree, "b.py", NOW + 500)
    assert progress._newest_code_commit(str(main), run) == NOW + 500


def test_progress_ignores_another_runs_branch(tmp_path: Path) -> None:
    main, _tree = _repo_with_worktree(tmp_path)
    run = replace(new_run(), units_repo=str(main))
    tree = _branch_worktree(main, tmp_path, "run/other-id/x")
    _commit_on(tree, "b.py", NOW + 500)
    assert progress._newest_code_commit(str(main), run) != NOW + 500


@pytest.mark.parametrize(
    ("command", "allowed"),
    [
        ("cat a.txt", True),
        ("head -n 5 a.txt | wc -l", True),
        ("sed -n '1,20p' a.py", True),
        ("rg -n foo src", True),
        ("git status", True),
        ("git log --oneline -5", True),
        ("git diff HEAD~1", True),
        ("ls -la", True),
        ("sed -i 's/a/b/' a.py", False),
        ("sed -n 'w out' a.py", False),
        ("cat a > b", False),
        ("cat a; rm b", False),
        ("cat a && rm b", False),
        ("echo $(rm b)", False),
        ("git diff --output=x", False),
        ("git commit -m x", False),
        ("rg --pre rm foo", False),
        ("tail -f log | tee out", False),
        ("python -c 'print(1)'", False),
        ("cat 'unclosed", False),
        ("", False),
    ],
)
def test_read_only_command(command: str, allowed: bool) -> None:
    assert read_only_command(command) is allowed


def test_owner_prompt_detaches_from_an_ended_run_for_good(tmp_path: Path) -> None:
    run = new_run()
    env = {"AGENT_RUNS_RUN_ID": run.id}
    send("claude-pre-bash.json", tmp_path, environ=env)
    with locked_run(run.id) as saved:
        saved.status = "ended"  # agent-ops end
    denied = send("claude-pre-write.json", tmp_path, environ=env, at=NOW + 2)
    assert json.loads(denied)["hookSpecificOutput"]["permissionDecision"] == "deny"
    send("claude-prompt-owner.json", tmp_path, environ=env, at=NOW + 3)
    assert bound(CLAUDE) is None
    assert send("claude-pre-write.json", tmp_path, environ=env, at=NOW + 4) == ""
    assert bound(CLAUDE) is None
    assert kinds().count("detach") == 1


def test_agent_ops_start_rebinds_from_an_adopted_run(tmp_path: Path) -> None:
    coord = tmp_path / ".coord"
    coord.mkdir()
    status = coord / "w1-status.json"
    status.write_text("{}")
    os.utime(status, (NOW, NOW))
    send(
        "claude-pre-bash.json",
        tmp_path,
        change=lambda p: p.update(tool_input={"command": "agent-ops start 8h job"}),
    )
    adopted = bound(CLAUDE)
    assert adopted is not None
    run = new_run()
    printed = f"{describe(run)}\n"
    send(
        "claude-post-bash.json",
        tmp_path,
        at=NOW + 2,
        change=post_output("agent-ops start 8h job", printed),
    )
    assert bound(CLAUDE) == run.id
    with locked_run(adopted) as old:
        assert CLAUDE not in old.sessions
    with locked_run(run.id) as new:
        assert new.sessions == [CLAUDE]
    assert kinds().count("rebind") == 1


def grok_start(exit_code: int, text: str) -> Callable[[Payload], None]:
    def change(payload: Payload) -> None:
        for key in ("tool_response", "toolResult"):
            response = cast("dict[str, object]", payload[key])
            response["output_for_prompt"] = text
            response["exit_code"] = exit_code
        for key in ("tool_input", "toolInput"):
            payload[key] = {"command": "agent-ops start 10m grok probe"}

    return change


def test_grok_start_binds_past_the_exit_line(tmp_path: Path) -> None:
    run = new_run("10m grok probe")
    text = f"exit: 0\n{describe(run)}\nBound when this session's next tool call runs.\n"
    send(
        "grok-post-shell-failed.json", tmp_path, at=NOW + 2, change=grok_start(0, text)
    )
    assert bound(GROK) == run.id


def test_grok_start_with_a_failed_exit_binds_nothing(tmp_path: Path) -> None:
    run = new_run("10m grok probe")
    text = f"exit: 1\n{describe(run)}\n"
    send(
        "grok-post-shell-failed.json", tmp_path, at=NOW + 2, change=grok_start(1, text)
    )
    assert bound(GROK) is None


def test_binding_through_start_retires_the_pending_note(tmp_path: Path) -> None:
    run = new_run()
    bind_pending(run, str(tmp_path), "tok", now=NOW)
    send(
        "claude-post-bash.json",
        tmp_path,
        at=NOW + 2,
        change=post_output("agent-ops start 8h job", f"{describe(run)}\n"),
    )
    assert bound(CLAUDE) == run.id
    send("grok-post-shell-failed.json", tmp_path, at=NOW + 77)
    assert bound(GROK) is None
    with locked_run(run.id) as saved:
        assert saved.sessions == [CLAUDE]


def test_crash_while_logging_the_crash_still_exits_zero(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def explode(*_args: object, **_kwargs: object) -> str:
        raise RuntimeError("no home")

    monkeypatch.setattr(hook, "handle", explode)
    monkeypatch.setattr(hook, "log_event", explode)
    monkeypatch.setenv("AGENT_RUNS_HOOK_HOST", "claude")
    monkeypatch.setattr("sys.stdin", _Stdin("{}"))
    assert hook.main(["PreToolUse"]) == 0
    assert "no home" in capsys.readouterr().err


class _Stdin:
    def __init__(self, text: str) -> None:
        self.text = text

    def read(self) -> str:
        return self.text


def coord_status(tmp_path: Path, modified: float) -> Path:
    coord = tmp_path / ".coord"
    coord.mkdir(exist_ok=True)
    status = coord / "w1-status.json"
    status.write_text("{}")
    os.utime(status, (modified, modified))
    return status


def enforce_deadline(tmp_path: Path) -> None:
    folder = tmp_path / "config" / "agent-ops"
    folder.mkdir(parents=True)
    (folder / "config.toml").write_text('[rules]\ndeadline = "enforce"\n')


def adopted_deadline() -> float:
    run_id = bound(CLAUDE)
    assert run_id is not None
    with locked_run(run_id) as run:
        assert run is not None
        return run.deadline


def test_coordinator_worker_deadline_follows_each_status_rewrite(
    tmp_path: Path,
) -> None:
    hour = 3600.0
    status = coord_status(tmp_path, NOW)
    send("claude-pre-bash.json", tmp_path, at=NOW + 1)
    first = bound(CLAUDE)
    assert first is not None
    assert adopted_deadline() == NOW + 12 * hour
    for later in (NOW + 5 * hour, NOW + 9 * hour):
        os.utime(status, (later, later))
        assert send("claude-pre-bash.json", tmp_path, at=later + 1) == ""
        assert bound(CLAUDE) == first
        assert adopted_deadline() == later + 12 * hour


def test_coordinator_worker_ends_12_hours_after_the_last_rewrite(
    tmp_path: Path,
) -> None:
    hour = 3600.0
    enforce_deadline(tmp_path)
    status = coord_status(tmp_path, NOW)
    send("claude-pre-bash.json", tmp_path, at=NOW + 1)
    os.utime(status, (NOW + 5 * hour, NOW + 5 * hour))
    assert send("claude-pre-bash.json", tmp_path, at=NOW + 5 * hour + 1) == ""
    assert adopted_deadline() == NOW + 17 * hour
    assert send("claude-pre-bash.json", tmp_path, at=NOW + 16 * hour) == ""
    late = send("claude-pre-write.json", tmp_path, at=NOW + 17 * hour + 1)
    assert late
    assert json.loads(late)["hookSpecificOutput"]["permissionDecision"] == "deny"
    run_id = bound(CLAUDE)
    assert run_id is not None
    with locked_run(run_id) as run:
        assert run is not None
        assert run.status == "wrapping-up"


def test_coordinator_worker_ended_by_deadline_is_not_renewed_or_readopted(
    tmp_path: Path,
) -> None:
    hour = 3600.0
    enforce_deadline(tmp_path)
    status = coord_status(tmp_path, NOW)
    send("claude-pre-bash.json", tmp_path, at=NOW + 1)
    run_id = bound(CLAUDE)
    assert run_id is not None
    deadline = adopted_deadline()
    send("claude-pre-write.json", tmp_path, at=NOW + 12 * hour + 1)
    send("claude-pre-write.json", tmp_path, at=NOW + 12 * hour + 16 * 60)
    with locked_run(run_id) as run:
        assert run is not None
        assert run.status == "ended"
    for later in (NOW + 13 * hour, NOW + 14 * hour):
        os.utime(status, (later, later))
        send("claude-pre-write.json", tmp_path, at=later + 1)
        with locked_run(run_id) as run:
            assert run is not None
            assert run.status == "ended"
            assert run.deadline == deadline
        assert bound(CLAUDE) == run_id
    assert kinds().count("adopt") == 1


def test_coordinator_worker_ended_by_deadline_stays_out_after_detaching(
    tmp_path: Path,
) -> None:
    hour = 3600.0
    enforce_deadline(tmp_path)
    status = coord_status(tmp_path, NOW)
    send("claude-pre-bash.json", tmp_path, at=NOW + 1)
    run_id = bound(CLAUDE)
    assert run_id is not None
    send("claude-pre-write.json", tmp_path, at=NOW + 12 * hour + 1)
    send("claude-pre-write.json", tmp_path, at=NOW + 12 * hour + 16 * 60)
    send("claude-prompt-owner.json", tmp_path, at=NOW + 12 * hour + 20 * 60)
    adopts = kinds().count("adopt")
    later = NOW + 13 * hour
    os.utime(status, (later, later))
    send("claude-pre-bash.json", tmp_path, at=later + 1)
    assert kinds().count("adopt") == adopts
    assert bound(CLAUDE) is None


def test_renewal_clears_a_stale_wrap_started(tmp_path: Path) -> None:
    hour = 3600.0
    status = coord_status(tmp_path, NOW)
    send("claude-pre-bash.json", tmp_path, at=NOW + 1)
    run_id = bound(CLAUDE)
    assert run_id is not None
    with locked_run(run_id) as run:
        assert run is not None
        run.wrap_started = NOW + 12 * hour + 5
    os.utime(status, (NOW + 13 * hour, NOW + 13 * hour))
    send("claude-pre-bash.json", tmp_path, at=NOW + 13 * hour + 1)
    with locked_run(run_id) as run:
        assert run is not None
        assert run.wrap_started is None


def enforce_mode(tmp_path: Path) -> None:
    folder = tmp_path / "config" / "agent-ops"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "config.toml").write_text('mode = "enforce"\n')


def pause_idle_session(tmp_path: Path, start: float) -> float:
    """Owner prompt at ``start``, then a tool call 121 minutes on that pauses."""
    send("claude-prompt-owner.json", tmp_path, at=start)
    paused = start + 121 * 60
    reply = send("claude-pre-bash.json", tmp_path, at=paused)
    assert json.loads(reply)["hookSpecificOutput"]["permissionDecision"] == "deny"
    return paused


def stop_decision(tmp_path: Path, at: float) -> object:
    reply = send("claude-stop.json", tmp_path, at=at)
    return json.loads(reply).get("decision") if reply else None


def write_report(path: Path, modified: float) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("done: x\n")
    os.utime(path, (modified, modified))


def test_second_pause_of_an_undeclared_session_blocks_again(tmp_path: Path) -> None:
    enforce_mode(tmp_path)
    report = Path(undeclared_report(CLAUDE))
    first = pause_idle_session(tmp_path, NOW)
    assert stop_decision(tmp_path, first + 1) == "block"
    write_report(report, first + 2)
    assert stop_decision(tmp_path, first + 3) != "block"
    second = pause_idle_session(tmp_path, first + 600)
    assert report.stat().st_mtime < second
    assert stop_decision(tmp_path, second + 1) == "block"
    write_report(report, second + 2)
    assert stop_decision(tmp_path, second + 3) != "block"


def test_report_written_after_the_pause_does_not_block(tmp_path: Path) -> None:
    enforce_mode(tmp_path)
    paused = pause_idle_session(tmp_path, NOW)
    write_report(Path(undeclared_report(CLAUDE)), paused + 1)
    assert stop_decision(tmp_path, paused + 2) != "block"
    with locked_session(CLAUDE) as session:
        assert session.pause_blocked is False


def test_session_file_without_paused_at_loads_as_none(tmp_path: Path) -> None:
    enforce_mode(tmp_path)
    pause_idle_session(tmp_path, NOW)
    with locked_session(CLAUDE) as session:
        assert session.paused_at is not None
    path = paths.session_file(CLAUDE)
    loaded: object = json.loads(path.read_text())
    assert isinstance(loaded, dict)
    data = {str(k): v for k, v in loaded.items()}
    del data["paused_at"]
    path.write_text(json.dumps(data))
    with locked_session(CLAUDE) as session:
        assert session.paused_at is None


@pytest.mark.parametrize(
    ("event", "fields"),
    [
        ("UserPromptSubmit", {"agent_id": "child"}),
        ("UserPromptSubmit", {"subagent_type": "reviewer"}),
        ("Stop", {"agent_id": "child"}),
        ("Stop", {"subagentType": "reviewer"}),
        ("Stop", {"reason": "shutdown"}),
        ("Stop", {"stop_hook_active": True}),
    ],
)
def test_inbox_offer_waits_for_the_receiver_turn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, event: str, fields: Payload
) -> None:
    from agent_ops import inbox_hooks

    monkeypatch.setattr(inbox_hooks, "reply", lambda *_: "offered")
    payload = {"session_id": CLAUDE, "cwd": str(tmp_path)}
    assert not hook.handle("claude", event, payload | fields, environ={}, now=NOW)
    assert hook.handle("claude", event, payload, environ={}, now=NOW + 1) == "offered"

"""Remote dispatches: main-only tasks stay here, briefs and branches come back."""

from __future__ import annotations

import json
import subprocess
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from agent_ops import (
    briefs,
    clean_receipt,
    dispatch_context,
    dispatch_offload,
    dispatch_scope,
    dispatch_worktree,
    divisions,
    message_idle,
    offload,
    offload_cleanup,
    offload_guard,
    offload_host,
    offload_local,
    offload_probe,
    offload_return,
    offload_return_adopt,
    offload_return_collect,
    offload_return_git,
)
from agent_ops.commands import CommandResult

if TYPE_CHECKING:
    from collections.abc import Sequence

    from agent_ops.commands import Runner

DID = "d-20261213-1636-dd7b"
HOST = "legion.example"


def _git(repo: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True
    )
    return done.stdout.strip()


def _commit(repo: Path, name: str, msg: str) -> str:
    _ = (repo / name).write_text(f"{msg}\n", encoding="utf-8")
    _ = _git(repo, "add", name)
    _ = _git(repo, "commit", "-m", msg)
    return _git(repo, "rev-parse", "HEAD")


def _env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, host_toml: str = "") -> Path:
    cfg = tmp_path / "cfg"
    (cfg / "agent-ops").mkdir(parents=True)
    (cfg / "agent-practice").mkdir(parents=True)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(cfg))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "st"))
    toml = '[divisions.agent-practice]\nshort = "ap"\nrepo_prefixes = ["agent-practice-"]\n'
    _ = (cfg / "agent-ops" / "config.toml").write_text(toml, encoding="utf-8")
    _ = (cfg / "agent-practice" / "host.toml").write_text(host_toml, encoding="utf-8")
    return tmp_path / "st" / "agent-ops"


def _git_via(remote: dict[str, Path]) -> Runner:
    """Run real git, mapping ``host:path`` fetch URLs to local paths."""

    def run(argv: Sequence[str]) -> CommandResult:
        args = [str(remote.get(a, a)) for a in argv]
        done = subprocess.run(
            ["git", *args], check=False, capture_output=True, text=True
        )
        return CommandResult(done.returncode, done.stdout, done.stderr)

    return run


def _ssh_briefs(
    rows: list[dict[str, object]], calls: list[str] | None = None
) -> Runner:
    def run(argv: Sequence[str]) -> CommandResult:
        if calls is not None:
            calls.append(" ".join(argv))
        return CommandResult(0, json.dumps(rows), "")

    return run


def _remote_brief(
    bid: str, severity: str, summary: str = "gate passed"
) -> dict[str, object]:
    return {
        "id": bid,
        "division": "agent-practice",
        "title": "gate: pass",
        "summary": summary,
        "severity": severity,
        "created": 1.0,
        "repo": "agent-practice-sprawl",
        "run_id": DID,
        "resolved": None,
    }


def _rec(
    repo: Path, remote_path: Path, mode: str = "build"
) -> offload_return.RemoteDispatch:
    return offload_return.RemoteDispatch(
        DID,
        "agent-practice",
        str(repo),
        mode,
        "legion",
        HOST,
        str(remote_path),
        "ao-sprawl-1",
        created_at=100.0,
    )


@pytest.mark.parametrize(
    ("task", "mode", "expect"),
    [
        ("Push master 7553629 to origin after the install gate.", "build", "pushes"),
        ("Fix the flaky test. Do not install, push or re-enable legion.", "build", ""),
        ("Never push; commit on your branch.", "build", ""),
        ("Tag the release.", "release", "release mode"),
        ("Run pkexec-queued systemctl restart foo.", "build", "pkexec-queued"),
        (
            "Edit ~/.config/agent-practice/host.toml for basement.",
            "build",
            "host config",
        ),
        ("Pick up handoff h-20261213-1654-6cba.", "build", "handoff"),
        (
            "Copy /main/state/plans/sys/a.md into /main/projects/restic-sets.",
            "build",
            "/main/projects",
        ),
        ("Make lizard function smells honor catalogue languages.", "build", ""),
    ],
)
def test_main_only_tasks_are_named(task: str, mode: str, expect: str) -> None:
    why = offload_guard.main_only_reason(task, mode, ("/main/projects", "/main/state"))
    assert (expect in why) if expect else why == ""


def test_main_only_task_stays_local_for_any_requested_host(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    host = '[offload_policy]\ndefault_machine = "auto"\n\n[[offload]]\nname = "legion"\nssh_host = "x"\n'
    _ = _env(tmp_path, monkeypatch, host)
    push = ("Push master to origin.", "build", None)
    for asked in ("", "auto", "offload", "legion"):
        assert dispatch_offload.launch_machine(asked, False, push)[0] == "local"
    plain = ("Fix lint.", "build", None)
    assert dispatch_offload.launch_machine("", False, plain)[0] == "auto"
    assert dispatch_offload.launch_machine("legion", False, plain)[0] == "legion"
    named = (f"Copy {offload_guard.state_roots()[1]}/plans/a.md here.", "garden", None)
    assert dispatch_offload.launch_machine("legion", False, named)[0] == "local"


@pytest.mark.master_gate
def test_offload_needs_a_live_master_from_this_machine(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[list[str]] = []

    def master(code: int, err: str) -> Runner:
        def run(argv: Sequence[str]) -> CommandResult:
            seen.append(list(argv))
            return CommandResult(code, "", err)

        return run

    assert offload_guard.master_error("legion", "lx", master(0, "")) == ""
    assert seen[-1] == ["lx", "true"]
    down = master(
        255, "peer-ssh: no SSH master from omarchy-main to lx, so nothing was run."
    )
    why = offload_guard.master_error("legion", "lx", down)
    assert "no live SSH master from this machine to offload host 'legion'" in why
    assert "peer-ssh: no SSH master" in why
    place = offload.Placement(offload.OffloadHost("legion", "lx"), "/r", "", True)
    monkeypatch.setattr(offload_guard, "make_runner", lambda *_a, **_k: down)
    with pytest.raises(ValueError, match="no live SSH master"):
        _ = dispatch_offload.placed_cwd(place, None, tmp_path, ("d-x", "build"))


def test_every_ssh_path_to_a_host_rides_peer_ssh(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert offload_return_git.GIT_SSH_ENV["GIT_SSH_COMMAND"] == "peer-ssh"
    assert offload_host.GIT_SSH_ENV == offload_return_git.GIT_SSH_ENV
    made: list[tuple[str, object]] = []

    def make(name: str, **kw: object) -> Runner:
        made.append((name, kw.get("env")))
        return lambda _argv: CommandResult(0, '{"cpu_pct": 1, "ram_pct": 2}', "")

    for mod in (offload_probe, offload_host, offload_cleanup, offload_local):
        monkeypatch.setattr(mod, "make_runner", make)
    host = offload.OffloadHost("legion", "lx", repo_root="/r")
    assert offload_probe.probe_host(host).reachable
    assert offload_host.ship_commit(host, "abc", Path("/repo")) == ""
    _ = offload_cleanup.ssh_run(host, None, "true")
    _ = offload_local.preapprove_remote_trust(host, "claude", "/w")
    assert made == [
        ("peer-ssh", None),
        ("git", offload_host.GIT_SSH_ENV),
        ("peer-ssh", None),
        ("peer-ssh", None),
    ]


@pytest.mark.master_gate
def test_master_gate_runs_before_the_probe_and_blocks_it() -> None:
    seen: list[list[str]] = []

    def ssh(code: int) -> Runner:
        def run(argv: Sequence[str]) -> CommandResult:
            seen.append(list(argv))
            return CommandResult(code, '{"cpu_pct": 1, "ram_pct": 2}', "peer-ssh: no")

        return run

    host = offload.OffloadHost("legion", "lx")
    down = offload_probe.probe_host(host, ssh(255))
    gated = (down.reachable, seen, "no live SSH master" in down.error)
    assert gated == (False, [["lx", "true"]], True)
    seen.clear()
    assert offload_probe.probe_host(host, ssh(0)).reachable
    assert (seen[0], seen[1][-2]) == (["lx", "true"], "lx")


def test_relay_files_remote_briefs_once_and_clean_sees_completion(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = _env(tmp_path, monkeypatch)
    rec = _rec(
        tmp_path / "agent-practice-sprawl",
        tmp_path / "offload" / f"dispatch-{DID}",
        "investigate",
    )
    stop = _remote_brief("b-20261213-1640-0000", "info", briefs.stop_summary(DID))
    rows = [stop, _remote_brief("b-20261213-1643-1109", "info")]
    calls: list[str] = []
    new, err = offload_return_collect.relay_briefs(rec, _ssh_briefs(rows, calls), state)
    assert err == ""
    assert HOST in calls[0]
    assert calls[0].startswith(f"{HOST} python3 -c ")
    assert new.relayed == ("b-20261213-1640-0000", "b-20261213-1643-1109")
    filed = briefs.list_briefs(state_dir=state)
    assert [b.run_id for b in filed] == [DID]
    assert "relayed from legion brief b-20261213-1643-1109" in filed[0].summary
    assert DID in clean_receipt.completion_brief_run_ids(state)
    again, _ = offload_return_collect.relay_briefs(new, _ssh_briefs(rows), state)
    assert again == new
    assert len(briefs.list_briefs(state_dir=state)) == 1


def test_unreachable_host_keeps_the_record_active(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = _env(tmp_path, monkeypatch)
    rec = _rec(tmp_path / "repo", tmp_path / "remote")
    offload_return.remember(rec, state)

    def down(_argv: Sequence[str]) -> CommandResult:
        return CommandResult(255, "", "ssh: connect to host legion.example: timed out")

    lines = offload_return_collect.collect(state, ssh=down, now=200.0)
    assert lines == [
        f"legion unreachable for {DID}: ssh: connect to host legion.example: timed out"
    ]
    assert offload_return.load(state)[0].status == "active"
    assert offload_return_collect.collect(
        state, ssh=down, now=100.0 + offload_return_collect.MAX_AGE_S + 1
    )[0].endswith("expired unreturned.")
    assert offload_return.load(state)[0].status == "closed"


def _remote_branch(tmp_path: Path) -> tuple[Path, Path, str]:
    repo = tmp_path / "agent-practice-sprawl"
    repo.mkdir()
    _ = _git(repo, "init", "-b", "main")
    _ = _git(repo, "config", "user.name", "T")
    _ = _git(repo, "config", "user.email", "t@e")
    _ = _commit(repo, "app.txt", "initial")
    warm = tmp_path / "warm"
    _ = subprocess.run(["git", "clone", "-q", str(repo), str(warm)], check=True)
    work = tmp_path / "offload" / f"dispatch-{DID}"
    _ = _git(warm, "worktree", "add", "-q", "-b", f"dispatch/{DID}", str(work), "HEAD")
    _ = _git(work, "config", "user.name", "T")
    _ = _git(work, "config", "user.email", "t@e")
    return repo, work, _commit(work, "smells.txt", "honor catalogue languages")


def test_build_branch_returns_and_merges_like_a_local_worker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = _env(tmp_path, monkeypatch)
    repo, work, tip = _remote_branch(tmp_path)
    offload_return.remember(_rec(repo, work), state)
    ssh = _ssh_briefs([_remote_brief("b-20261213-1643-1109", "info")])
    git = _git_via({f"{HOST}:{work}": work})
    lines = offload_return_collect.collect(state, ssh=ssh, git=git, now=150.0)
    assert lines == [
        f"Returned dispatch/{DID} ({tip[:7]}) from legion; integration merges it next."
    ]
    (tracked,) = dispatch_worktree.load_worktrees(state)
    assert (tracked.branch, tracked.status, Path(tracked.worktree).parent.name) == (
        f"dispatch/{DID}",
        "active",
        ".worktrees",
    )
    assert _git(repo, "for-each-ref", "refs/offload") == ""
    result = dispatch_worktree.integrate_dispatch(
        tracked, git=git, state_dir=state, agent_statuses={}
    )
    assert result.outcome == "merged"
    assert (repo / "smells.txt").is_file()
    assert offload_return.load(state)[0].status == "returned"
    assert offload_return_collect.collect(state, ssh=ssh, git=git, now=160.0) == []


def test_blocked_or_readonly_remote_work_closes_without_a_fetch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = _env(tmp_path, monkeypatch)
    fetches: list[list[str]] = []

    def git(argv: Sequence[str]) -> CommandResult:
        fetches.append(list(argv))
        return CommandResult(1, "", "unexpected")

    offload_return.remember(_rec(tmp_path, tmp_path / "w"), state)
    blocked = _ssh_briefs(
        [_remote_brief("b-20261213-1655-8f00", "blocker", "needs main")]
    )
    assert offload_return_collect.collect(state, ssh=blocked, git=git, now=150.0) == []
    assert offload_return.load(state)[0].detail == "worker filed blocker"
    assert fetches == []


def test_unrelated_branch_files_a_blocker_and_merges_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = _env(tmp_path, monkeypatch)
    repo, work, _tip = _remote_branch(tmp_path)
    other = _git(work, "commit-tree", "-m", "orphan", _git(work, "write-tree"))
    _ = _git(work, "reset", "-q", "--hard", other)
    offload_return.remember(_rec(repo, work), state)
    ssh = _ssh_briefs([_remote_brief("b-20261213-1643-1109", "info")])
    lines = offload_return_collect.collect(
        state, ssh=ssh, git=_git_via({f"{HOST}:{work}": work}), now=150.0
    )
    assert "does not descend from its base" in lines[0]
    assert dispatch_worktree.load_worktrees(state) == []
    assert any(b.severity == "blocker" for b in briefs.list_briefs(state_dir=state))


def test_remote_launch_is_tracked_and_told_how_work_returns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = _env(tmp_path, monkeypatch)
    quoted = briefs.add_brief(
        briefs.BriefInput(
            "agent-practice", "Approval design", "Write the plan.", "decision"
        )
    )
    host = offload.OffloadHost("legion", HOST)
    ctx = dispatch_context.DispatchContext(
        tmp_path / "agent-practice-ops",
        divisions.Division("agent-practice"),
        "build",
        DID,
        None,
        launch_cwd=f"/mnt/data/offload/dispatch-{DID}",
        offload_host=host,
        task=f"Follow {quoted.id}.",
    )
    note = dispatch_scope.track_remote(ctx, "ao-worker")
    assert f"commit cleanly on `dispatch/{DID}`" in note
    assert "Do not push and do not SSH back" in note
    assert "Report only with `agent-ops brief add`" in note
    assert "Never use `agent-ops message` or `agent-ops handoff add`" in note
    assert "question in a `decision` brief" in note
    assert "the lead answers by typing into this pane" in note
    assert f"{quoted.id} [decision] Approval design: Write the plan." in note
    (rec,) = offload_return.load(state)
    assert (rec.host, rec.ssh_host, rec.remote_path, rec.agent) == (
        "legion",
        HOST,
        f"/mnt/data/offload/dispatch-{DID}",
        "ao-worker",
    )
    readonly = offload_return.remote_note(
        offload_return.RemoteDispatch(
            DID, "sys", "/r", "investigate", "basement", "bx", "/w"
        ),
        "",
    )
    assert "fetches" not in readonly
    assert "commit cleanly" not in readonly
    local = dispatch_context.DispatchContext(
        tmp_path, divisions.Division("x"), "build", "d-2", None
    )
    assert dispatch_scope.track_remote(local, "a") == ""


def test_adopt_tracks_an_earlier_remote_dispatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = _env(tmp_path, monkeypatch)
    (state / "dispatches").mkdir(parents=True)
    record = {
        "dispatch_id": DID,
        "division": "agent-practice",
        "repo": "/p/agent-practice-sprawl",
        "mode": "build",
        "agent": "ao-x",
        "machine": "legion",
    }
    _ = (state / "dispatches" / f"{DID}.json").write_text(
        json.dumps(record), encoding="utf-8"
    )
    assert offload_return_adopt.recorded_machine(DID) == "legion"
    rec = offload_return_adopt.adopt(
        DID, ("legion", HOST, "/mnt/data/offload", "/home/u/Work")
    )
    assert rec.remote_path == f"/mnt/data/offload/dispatch-{DID}"
    warm = offload_return_adopt.adopt(DID, ("legion", HOST, "", "/home/u/Work"))
    assert (
        warm.remote_path
        == f"/home/u/Work/agent-practice-sprawl/.worktrees/dispatch-{DID}"
    )
    assert [r.dispatch_id for r in offload_return.load()] == [DID]
    with pytest.raises(ValueError, match="no dispatch record"):
        _ = offload_return_adopt.adopt(DID, ("basement", "bx", "", "/w"))


@pytest.mark.parametrize("case", ["blocked", "no commits", "live", "saved", "conflict"])
def test_manual_return_recovers_only_committed_work_from_a_blocked_dispatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    state = _env(tmp_path, monkeypatch)
    repo, work, tip = _remote_branch(tmp_path)
    base = _git(repo, "rev-parse", "HEAD")
    (state / "dispatches").mkdir(parents=True)
    _ = (state / "dispatches" / f"{DID}.json").write_text(
        json.dumps({"repo": str(repo), "machine": "legion", "mode": "build"}),
        encoding="utf-8",
    )
    offload_return.remember(replace(_rec(repo, work), base_commit=base), state)
    ssh = _ssh_briefs(
        []
        if case == "live"
        else [_remote_brief("b-20261213-1655-8f00", "blocker", "needs main")]
    )
    if case == "no commits":
        _ = _git(work, "reset", "--hard", base)
    git = _git_via({f"{HOST}:{work}": work})
    assert offload_return_collect.collect(state, ssh=ssh, git=git, now=150.0) == []
    if case != "live":
        assert offload_return.load(state)[0].status == "closed"
        (blocker,) = briefs.list_briefs(state_dir=state)
        _ = briefs.resolve_brief(blocker.id, state_dir=state)

    branch = f"offload/{DID}"
    ref = f"refs/heads/{branch}"
    if case in {"saved", "conflict"}:
        _ = _git(
            repo, "fetch", "-q", str(work), f"{tip if case == 'saved' else base}:{ref}"
        )
    hosts = [("legion", HOST, str(work.parent), "")]
    (line,) = offload_return_adopt.adopt_and_collect(DID, hosts, ssh=ssh, git=git)
    if case == "live":
        assert "nothing to return yet" in line
        assert not (repo / ".git" / "FETCH_HEAD").exists()
    else:
        assert "blocker" in line
        assert {
            "no commits": "returned no commits",
            "conflict": f"Could not save {branch}",
        }.get(case, f"Returned {branch} ({tip[:7]})") in line
    expected = {"blocked": tip, "saved": tip, "conflict": base}.get(case, "")
    assert _git(repo, "for-each-ref", "--format=%(objectname)", ref) == expected
    assert _git(repo, "rev-parse", "HEAD") == base
    assert dispatch_worktree.load_worktrees(state) == []
    if case in {"blocked", "saved"}:
        (again,) = offload_return_adopt.adopt_and_collect(DID, hosts, ssh=ssh, git=git)
        assert f"already returned ({tip})" in again
    if case == "conflict":
        assert offload_return.load(state)[0].status == "closed"


def test_recorded_remote_pane_resolves_there_before_a_local_twin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    host = '[[offload]]\nname = "legion"\nenabled = false\nherdr_machine = "l-legion"\n'
    state = _env(tmp_path, monkeypatch, host)
    (state / "dispatches").mkdir(parents=True)
    rec = {
        "dispatch_id": DID,
        "agent": "ao-remote",
        "pane": "w5:p1",
        "machine": "legion",
    }
    _ = (state / "dispatches" / f"{DID}.json").write_text(
        json.dumps(rec), encoding="utf-8"
    )
    rows = {
        "": [{"name": "local-twin", "pane_id": "w5:p1", "agent_status": "idle"}],
        "l-legion": [{"name": "ao-remote", "pane_id": "w5:p1", "agent_status": "idle"}],
    }

    def herdr(argv: Sequence[str]) -> CommandResult:
        cmd = list(argv)
        mach, sub = (cmd[1], cmd[2:]) if cmd[:1] == ["--machine"] else ("", cmd)
        if sub[:2] == ["agent", "list"]:
            return CommandResult(0, json.dumps({"result": {"agents": rows[mach]}}), "")
        return CommandResult(1, "", "no")

    found = message_idle.resolve_herdr_target("w5:p1", herdr)
    assert found is not None
    assert (found[0].get("name"), found[2]) == ("ao-remote", "l-legion")
    local = message_idle.resolve_herdr_target("local-twin", herdr)
    assert local is not None
    assert local[2] == ""


INFO = [_remote_brief("b-20261213-1643-1109", "info")]


@pytest.mark.parametrize(
    ("step", "stderr", "said"),
    [
        ("fetch", "fatal: Could not read from remote repository.", "Could not fetch"),
        ("rev-parse", "fatal: Needed a single revision", "Could not read"),
    ],
)
def test_git_fetch_failure_is_an_error_never_no_commits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, step: str, stderr: str, said: str
) -> None:
    state = _env(tmp_path, monkeypatch)
    offload_return.remember(_rec(tmp_path, tmp_path / "w"), state)

    def git(argv: Sequence[str]) -> CommandResult:
        return CommandResult(*((255, "", stderr) if step in argv else (0, "", "")))

    lines = offload_return_collect.collect(
        state, ssh=_ssh_briefs(INFO), git=git, now=150.0
    )
    assert len(lines) == 1
    assert lines[0].startswith(f"{said} dispatch/{DID} ")
    assert lines[0].endswith(stderr)
    assert offload_return.load(state)[0].status == "active"
    assert all(b.severity == "info" for b in briefs.list_briefs(state_dir=state))


@pytest.mark.parametrize("base", ["none", "older", "tip"])
def test_tip_already_in_head_returns_as_merged_whatever_base_was_recorded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, base: str
) -> None:
    state = _env(tmp_path, monkeypatch)
    repo, work, tip = _remote_branch(tmp_path)
    older = _git(repo, "rev-parse", "HEAD")
    rec = _rec(repo, work)
    if base == "tip":
        rec = replace(rec, base_commit=older)
        _ = _git(work, "reset", "-q", "--hard", older)
    else:
        rec = replace(rec, base_commit=older if base == "older" else "")
        _ = _git(repo, "fetch", "-q", str(work), f"dispatch/{DID}")
        _ = _git(repo, "merge", "-q", "--no-ff", "-m", "merge", "FETCH_HEAD")
    offload_return.remember(rec, state)
    git = _git_via({f"{HOST}:{work}": work})
    lines = offload_return_collect.collect(
        state, ssh=_ssh_briefs(INFO), git=git, now=150.0
    )
    said = "returned no commits" if base == "tip" else f"is already merged at {tip[:7]}"
    assert lines == [f"Remote dispatch {DID} on legion {said}."]
    assert offload_return.load(state)[0].status == "returned"
    assert dispatch_worktree.load_worktrees(state) == []

"""Remote dispatches: main-only tasks stay here, briefs and branches come back."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from agent_ops import (
    briefs,
    clean_receipt,
    desk_hook,
    dispatch_context,
    dispatch_offload,
    dispatch_scope,
    dispatch_worktree,
    divisions,
    merge_holds,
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
from agent_ops.commands import CommandResult, make_runner

if TYPE_CHECKING:
    from collections.abc import Sequence

    from agent_ops.commands import Runner

DID = "d-20261213-1636-dd7b"
HOST = "laptop.example"
GIT = make_runner("git")
type RemoteBranch = tuple[Path, offload_return.RemoteDispatch, Runner, str]


def _git(repo: Path, *args: str) -> str:
    done = GIT(("-C", str(repo), *args))
    assert done.returncode == 0, done.stderr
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
    state = tmp_path / "st" / "agent-ops"
    (state / "dispatches").mkdir(parents=True)
    return state


def _git_via(work: Path) -> Runner:

    def run(argv: Sequence[str]) -> CommandResult:
        return GIT([str(work) if a == f"{HOST}:{work}" else a for a in argv])

    return run


def _ssh_briefs(
    rows: list[dict[str, object]], calls: list[str] | None = None
) -> Runner:
    def run(argv: Sequence[str]) -> CommandResult:
        if calls is not None:
            calls.append(" ".join(argv))
        return CommandResult(0, "{}" if "receipts" in argv[1] else json.dumps(rows))

    return run


def _collect_briefs(
    state: Path, git: Runner, rows: list[dict[str, object]]
) -> list[str]:
    return offload_return_collect.collect(
        state, ssh=_ssh_briefs(rows), git=git, now=150.0
    )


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
        "laptop",
        HOST,
        str(remote_path),
        created_at=100.0,
    )


@pytest.mark.parametrize(
    ("task", "mode", "expect"),
    [
        ("Push master 7553629 to origin after the install gate.", "build", "pushes"),
        ("Fix the flaky test. Do not install, push or re-enable laptop.", "build", ""),
        ("Never push; commit on your branch.", "build", ""),
        ("Tag the release.", "release", "release mode"),
        ("Run pkexec-queued systemctl restart foo.", "build", "pkexec-queued"),
        ("Edit ~/.config/agent-practice/host.toml.", "build", "host config"),
        ("Pick up handoff h-20261213-1654-6cba.", "build", "handoff"),
        (
            "Copy /main/state/plans/a.md into /main/projects/r.",
            "build",
            "/main/projects",
        ),
        ("Make lizard function smells honor catalogue languages.", "build", ""),
    ],
)
def test_main_only_tasks_are_named(task: str, mode: str, expect: str) -> None:
    why = offload_guard.main_only_reason(task, mode, ("/main/projects", "/main/state"))
    assert (expect in why) if expect else why == ""


def test_main_only_task_stays_local_under_auto_placement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    host = '[offload_policy]\ndefault_machine = "auto"\n\n[[offload]]\nname = "laptop"\nssh_host = "x"\n'
    _ = _env(tmp_path, monkeypatch, host)
    push = ("Push master to origin.", "build", None)
    for asked in ("", "auto", "offload"):
        assert dispatch_offload.launch_machine(asked, False, push)[0] == "local"
    plain = ("Fix lint.", "build", None)
    assert dispatch_offload.launch_machine("", False, plain)[0] == "auto"
    assert dispatch_offload.launch_machine("laptop", False, plain)[0] == "laptop"


@pytest.mark.master_gate
def test_offload_needs_a_live_master_from_this_machine(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[list[str]] = []

    def allowed(argv: Sequence[str]) -> CommandResult:
        seen.append(list(argv))
        return CommandResult(0)

    assert offload_guard.master_error("laptop", "lx", allowed) == ""
    assert seen == [["lx", "true"]]

    def down(_argv: Sequence[str]) -> CommandResult:
        return CommandResult(255, stderr="peer-ssh: no SSH master to lx")

    why = offload_guard.master_error("laptop", "lx", down)
    assert "no live SSH master from this machine to offload host 'laptop'" in why
    assert "peer-ssh: no SSH master" in why
    place = offload.Placement(offload.OffloadHost("laptop", "lx"), "/r", "", True)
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
    host = offload.OffloadHost("laptop", "lx", repo_root="/r")
    assert offload_probe.probe_host(host).reachable
    assert offload_host.ship_commit(host, "abc", Path("/repo")) == ""
    _ = offload_cleanup.ssh_run(host, None, "true")
    _ = offload_local.preapprove_remote_trust(host, "claude", "/w")
    peer = ("peer-ssh", None)
    assert made == [peer, ("git", offload_host.GIT_SSH_ENV), peer, peer]


@pytest.mark.master_gate
def test_probe_preserves_no_master_diagnosis_without_a_separate_preflight() -> None:
    seen: list[list[str]] = []

    def ssh(code: int) -> Runner:
        def run(argv: Sequence[str]) -> CommandResult:
            seen.append(list(argv))
            return CommandResult(code, '{"cpu_pct": 1, "ram_pct": 2}', "peer-ssh: no")

        return run

    host = offload.OffloadHost("laptop", "lx")
    down = offload_probe.probe_host(host, ssh(255))
    gated = (down.reachable, seen, "no live SSH master" in down.error)
    assert gated == (
        False,
        [["-o", "BatchMode=yes", "-o", "ConnectTimeout=5", "lx", offload_probe._PROBE]],
        True,
    )
    seen.clear()
    assert offload_probe.probe_host(host, ssh(0)).reachable
    assert seen == [
        ["-o", "BatchMode=yes", "-o", "ConnectTimeout=5", "lx", offload_probe._PROBE]
    ]


def test_relay_keeps_work_and_handoff_id_of_remote_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """b-20261228-1206-d446 item 1: a relayed history result kept its quiet marks."""
    state = _env(tmp_path, monkeypatch)
    rec = _rec(tmp_path / "agent-practice-sprawl", tmp_path / "offload", "investigate")
    rows = [
        {**_remote_brief("b-20261228-1200-0001", "info"), "work": "history"},
        {
            **_remote_brief("b-20261228-1201-0002", "info", "answered"),
            "handoff_id": "h-20261228-1200-abcd",
        },
    ]
    _, err = offload_return_collect.relay_briefs(rec, _ssh_briefs(rows), state)
    filed = briefs.list_briefs(include_resolved=True, state_dir=state)
    kept = sorted((b.work, b.handoff_id, b.is_quiet_result) for b in filed)
    assert (err, kept) == (
        "",
        [("", "h-20261228-1200-abcd", True), ("history", "", True)],
    )


def test_relay_files_remote_briefs_once_and_clean_sees_completion(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = _env(tmp_path, monkeypatch)
    rec = _rec(tmp_path / "agent-practice-sprawl", tmp_path / "offload", "investigate")
    stop = _remote_brief("b-20261213-1640-0000", "info", briefs.stop_summary(DID))
    answer = _remote_brief("b-20261213-1643-1109", "info")
    rows = [stop, {**answer, "title": "Investigation answer"}]
    calls: list[str] = []
    woken: list[tuple[str, str]] = []
    desk_hook.register(lambda target, reason: woken.append((target, reason)) or "awake")
    new, err = offload_return_collect.relay_briefs(rec, _ssh_briefs(rows, calls), state)
    assert err == ""
    assert calls[0].startswith(f"{HOST} python3 -c ")
    assert new.relayed == ("b-20261213-1640-0000", "b-20261213-1643-1109")
    assert (len(woken), woken[0][0], DID in woken[0][1]) == (1, "agent-practice", True)
    filed = briefs.list_briefs(state_dir=state)
    assert [b.run_id for b in filed] == [DID]
    assert "relayed from laptop brief b-20261213-1643-1109" in filed[0].summary
    assert DID in clean_receipt.completion_brief_run_ids(state)
    again, _ = offload_return_collect.relay_briefs(new, _ssh_briefs(rows), state)
    assert again == new
    assert len(briefs.list_briefs(state_dir=state)) == 1
    assert len(woken) == 1


def test_unreachable_host_keeps_the_record_active(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = _env(tmp_path, monkeypatch)
    offload_return.remember(_rec(tmp_path / "repo", tmp_path / "remote"), state)

    error = f"ssh: connect to host {HOST}: timed out"

    def down(_argv: Sequence[str]) -> CommandResult:
        return CommandResult(255, stderr=error)

    assert offload_return_collect.collect(state, ssh=down, now=200.0) == [
        f"laptop unreachable for {DID}: {error}"
    ]
    assert offload_return.load(state)[0].status == "active"
    woken: list[tuple[str, str]] = []
    desk_hook.register(lambda target, reason: woken.append((target, reason)) or "awake")
    assert offload_return_collect.collect(
        state, ssh=down, now=100.0 + offload_return_collect.MAX_AGE_S + 1
    )[0].endswith("expired unreturned.")
    assert offload_return.load(state)[0].status == "closed"
    assert any(b.severity == "blocker" for b in briefs.list_briefs(state_dir=state))
    assert [target for target, _ in woken] == ["agent-practice"]


@pytest.mark.parametrize("reason", ["cancelled", "superseded by d-20261216-1916-0001"])
def test_expiry_skips_retired_remote_dispatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reason: str
) -> None:
    state = _env(tmp_path, monkeypatch)
    rec = _rec(tmp_path / "repo", tmp_path / "remote")
    offload_return.remember(rec, state)
    _ = merge_holds.add_hold(merge_holds.new_hold(DID, reason, "lead"), state_dir=state)
    calls: list[str] = []
    assert (
        offload_return_collect.collect(
            state,
            ssh=_ssh_briefs([], calls),
            now=rec.created_at + offload_return_collect.MAX_AGE_S + 1,
        )
        == []
    )
    assert calls == []
    assert briefs.list_briefs(state_dir=state) == []


@pytest.fixture
def remote_branch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> RemoteBranch:
    state = _env(tmp_path, monkeypatch)
    repo = tmp_path / "agent-practice-sprawl"
    _ = _git(tmp_path, "init", "-b", "main", str(repo))
    _ = _git(repo, "config", "user.name", "T")
    _ = _git(repo, "config", "user.email", "t@e")
    _ = _commit(repo, "app.txt", "initial")
    warm = tmp_path / "warm"
    _ = _git(tmp_path, "clone", "-q", str(repo), str(warm))
    work = tmp_path / "offload" / f"dispatch-{DID}"
    _ = _git(warm, "worktree", "add", "-q", "-b", f"dispatch/{DID}", str(work), "HEAD")
    _ = _git(warm, "config", "user.name", "T")
    _ = _git(warm, "config", "user.email", "t@e")
    rec = _rec(repo, work)
    offload_return.remember(rec, state)
    tip = _commit(work, "smells.txt", "honor catalogue languages")
    return state, rec, _git_via(work), tip


def test_build_branch_returns_receipts_and_merges_like_a_local_worker(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    remote_branch: RemoteBranch,
) -> None:
    state, rec, git, tip = remote_branch
    repo = Path(rec.repo)
    receipt = Path("agent-practice", "receipts", repo.name, tip)
    remote_state = tmp_path / "remote-st"
    shot = Path("sandbox-install--bar", "0-shot", "bar.png")
    payload = b"\x89PNG\r\n\x1a\nfake"
    (remote_state / receipt / shot).parent.mkdir(parents=True)
    _ = (remote_state / receipt / shot).write_bytes(payload)
    manifest = Path("sandbox-install--bar.json")
    _ = (remote_state / receipt / manifest).write_text(tip, encoding="utf-8")
    (state.parent / receipt).mkdir(parents=True)
    stale = state.parent / receipt / "stale.json"
    stale.touch()

    dump = make_runner("sh", env={"XDG_STATE_HOME": str(remote_state)})

    passed = [
        _remote_brief("b-20261213-1643-1109", "info", f"gate passed\ncommit: {tip}")
    ]

    def ssh(argv: Sequence[str]) -> CommandResult:
        if "receipts" in argv[1]:
            return dump(("-c", argv[1]))
        return CommandResult(0, json.dumps(passed))

    for raw_out, expected in (
        ("not-json", "unreadable receipt list"),
        ('{"good.json":"YQ==","../escape.json":"YQ=="}', "unsafe receipt path"),
        ('{".":"YQ=="}', "unsafe receipt path"),
        (json.dumps({"bad\x00name": "YQ=="}), "unsafe receipt path"),
    ):
        unchanged, err = offload_return_git.return_branch(
            rec, git, state, ssh=lambda _argv, body=raw_out: CommandResult(0, body)
        )
        assert unchanged == rec
        assert expected in err
    assert list((state.parent / receipt).iterdir()) == [stale]
    assert not (stale.parent.parent / "escape.json").exists()
    rename = Path.rename

    def fail_install(path: Path, target: Path) -> Path:
        if path.name.startswith(f".{tip}-"):
            raise OSError("receipt rename failed")
        return rename(path, target)

    collect = offload_return_collect.collect
    with monkeypatch.context() as patch:
        patch.setattr(Path, "rename", fail_install)
        (error,) = collect(state, ssh=ssh, git=git, now=150.0)
        assert error.endswith("receipt rename failed")
    assert stale.is_file()
    lines = collect(state, ssh=ssh, git=git, now=150.0)
    assert lines == [
        f"Returned dispatch/{DID} ({tip[:7]}) from laptop; integration merges it next."
    ]
    assert not stale.exists()
    assert (state.parent / receipt / shot).read_bytes() == payload
    assert (state.parent / receipt / manifest).read_text("utf-8") == tip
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
    assert collect(state, ssh=ssh, git=git, now=160.0) == []


def test_blocked_or_readonly_remote_work_closes_without_a_fetch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = _env(tmp_path, monkeypatch)
    fetches: list[list[str]] = []

    def git(argv: Sequence[str]) -> CommandResult:
        fetches.append(list(argv))
        return CommandResult(1, "", "unexpected")

    offload_return.remember(_rec(tmp_path, tmp_path / "w"), state)
    blocked = _ssh_briefs(BLOCKER)
    assert offload_return_collect.collect(state, ssh=blocked, git=git, now=150.0) == []
    assert offload_return.load(state)[0].detail == "worker filed blocker"
    assert fetches == []


def test_unrelated_branch_files_a_blocker_and_merges_nothing(
    remote_branch: RemoteBranch,
) -> None:
    state, rec, git, _ = remote_branch
    work = Path(rec.remote_path)
    other = _git(work, "commit-tree", "-m", "orphan", _git(work, "write-tree"))
    _ = _git(work, "reset", "-q", "--hard", other)
    woken: list[tuple[str, str]] = []
    desk_hook.register(lambda target, reason: woken.append((target, reason)) or "awake")
    ssh = _ssh_briefs(INFO)
    lines = offload_return_collect.collect(state, ssh=ssh, git=git, now=150.0)
    assert "does not descend from its base" in lines[0]
    assert dispatch_worktree.load_worktrees(state) == []
    assert any(b.severity == "blocker" for b in briefs.list_briefs(state_dir=state))
    assert any("[blocker]" in r for _, r in woken)


def test_remote_launch_is_tracked_and_told_how_work_returns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = _env(tmp_path, monkeypatch)
    quoted = briefs.add_brief(
        briefs.BriefInput(
            "agent-practice", "Approval design", "Write the plan.", "decision"
        )
    )
    host = offload.OffloadHost("laptop", HOST)
    ctx = dispatch_context.DispatchContext(
        tmp_path / "agent-practice-ops",
        divisions.Division("agent-practice"),
        "build",
        DID,
        None,
        launch_cwd=f"/mnt/data/offload/dispatch-{DID}",
        offload_host=host,
        task=f"Follow {quoted.id}.",
        base_commit="a" * 40,
    )
    note = dispatch_scope.track_remote(ctx, "ao-worker")
    assert f"commit cleanly on `dispatch/{DID}`" in note
    assert "commit: <full SHA>" in note
    assert "Do not push and do not SSH back" in note
    assert "Report only with `agent-ops brief add`" in note
    assert "Never use `agent-ops message` or `agent-ops handoff add`" in note
    assert "question in a `decision` brief" in note
    assert "the lead answers by typing into this pane" in note
    assert f"{quoted.id} [decision] Approval design: Write the plan." in note
    (rec,) = offload_return.load(state)
    assert (rec.host, rec.ssh_host, rec.remote_path, rec.agent) == (
        "laptop",
        HOST,
        f"/mnt/data/offload/dispatch-{DID}",
        "ao-worker",
    )
    assert rec.base_commit == "a" * 40
    readonly = offload_return.remote_note(replace(rec, mode="investigate"), "")
    assert "fetches" not in readonly
    assert "commit cleanly" not in readonly
    assert dispatch_scope.track_remote(replace(ctx, offload_host=None), "a") == ""


def test_adopt_tracks_an_earlier_remote_dispatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = _env(tmp_path, monkeypatch)
    record = {
        "dispatch_id": DID,
        "division": "agent-practice",
        "repo": "/p/agent-practice-sprawl",
        "mode": "build",
        "agent": "ao-x",
        "machine": "laptop",
    }
    _ = (state / "dispatches" / f"{DID}.json").write_text(
        json.dumps(record), encoding="utf-8"
    )
    assert offload_return_adopt.recorded_machine(DID) == "laptop"
    rec = offload_return_adopt.adopt(
        DID, ("laptop", HOST, "/mnt/data/offload", "/home/u/Work")
    )
    assert rec.remote_path == f"/mnt/data/offload/dispatch-{DID}"
    warm = offload_return_adopt.adopt(DID, ("laptop", HOST, "", "/home/u/Work"))
    warm_root = "/home/u/Work/agent-practice-sprawl/.worktrees"
    assert warm.remote_path == f"{warm_root}/dispatch-{DID}"
    assert [r.dispatch_id for r in offload_return.load()] == [DID]
    with pytest.raises(ValueError, match="no dispatch record"):
        _ = offload_return_adopt.adopt(DID, ("server", "bx", "", "/w"))


@pytest.mark.parametrize("case", ["blocked", "no commits", "live", "saved", "conflict"])
def test_manual_return_recovers_only_committed_work_from_a_blocked_dispatch(
    remote_branch: RemoteBranch, case: str
) -> None:
    state, rec, git, tip = remote_branch
    repo, work = Path(rec.repo), Path(rec.remote_path)
    base = _git(repo, "rev-parse", "HEAD")
    _ = (state / "dispatches" / f"{DID}.json").write_text(
        json.dumps({"repo": str(repo), "machine": "laptop", "mode": "build"}),
        encoding="utf-8",
    )
    offload_return.remember(replace(rec, base_commit=base), state)
    ssh = _ssh_briefs([] if case == "live" else BLOCKER)
    if case == "no commits":
        _ = _git(work, "reset", "--hard", base)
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
    hosts = [("laptop", HOST, str(work.parent), "")]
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
    host = '[[offload]]\nname = "laptop"\nenabled = false\nherdr_machine = "l-laptop"\n'
    state = _env(tmp_path, monkeypatch, host)
    rec = {"dispatch_id": DID, "agent": "ao-remote", "pane": "w5:p1"}
    _ = (state / "dispatches" / f"{DID}.json").write_text(
        json.dumps(rec | {"machine": "laptop"}), encoding="utf-8"
    )
    rows = {
        "": [{"name": "local-twin", "pane_id": "w5:p1", "agent_status": "idle"}],
        "l-laptop": [{"name": "ao-remote", "pane_id": "w5:p1", "agent_status": "idle"}],
    }

    def herdr(argv: Sequence[str]) -> CommandResult:
        cmd = list(argv)
        mach, sub = (cmd[1], cmd[2:]) if cmd[:1] == ["--machine"] else ("", cmd)
        if sub[:2] == ["agent", "list"]:
            return CommandResult(0, json.dumps({"result": {"agents": rows[mach]}}), "")
        return CommandResult(1, "", "no")

    found = message_idle.resolve_herdr_target("w5:p1", herdr)
    assert found is not None
    assert (found[0].get("name"), found[2]) == ("ao-remote", "l-laptop")
    local = message_idle.resolve_herdr_target("local-twin", herdr)
    assert local is not None
    assert local[2] == ""


INFO = [_remote_brief("b-20261213-1643-1109", "info")]
BLOCKER = [_remote_brief("b-20261213-1655-8f00", "blocker", "needs main")]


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

    (line,) = _collect_briefs(state, git, INFO)
    assert line.startswith(f"{said} dispatch/{DID} ")
    assert line.endswith(stderr)
    assert offload_return.load(state)[0].status == "active"
    assert all(b.severity == "info" for b in briefs.list_briefs(state_dir=state))


@pytest.mark.parametrize("base", ["none", "older", "tip", "none-unadvanced"])
def test_tip_in_head_is_merged_only_when_it_advanced_past_its_base(
    remote_branch: RemoteBranch, base: str
) -> None:
    state, rec, git, tip = remote_branch
    repo, work = Path(rec.repo), Path(rec.remote_path)
    older = _git(repo, "rev-parse", "HEAD")
    rec = replace(rec, base_commit="" if base.startswith("none") else older)
    unadvanced = base in {"tip", "none-unadvanced"}
    if unadvanced:
        _ = _git(work, "reset", "-q", "--hard", older)
    else:
        _ = _git(repo, "fetch", "-q", str(work), f"dispatch/{DID}")
        _ = _git(repo, "merge", "-q", "--no-ff", "-m", "merge", "FETCH_HEAD")
    assert dispatch_worktree.for_mode("build", repo, DID, rec.division, rec.agent)
    offload_return.remember(rec, state)
    # A legacy record with no base needs the gate brief to name the merged tip.
    gate = [_remote_brief("b-20261213-1643-1109", "info", f"done\ncommit: {tip}")]
    lines = _collect_briefs(state, git, gate)
    said = "returned no commits" if unadvanced else f"is already merged at {tip[:7]}"
    assert lines == [f"Remote dispatch {DID} on laptop {said}."]
    assert offload_return.load(state)[0].status == "returned"
    assert dispatch_worktree.load_worktrees(state)[0].status == (
        "returned" if unadvanced else "merged"
    )


def test_legacy_record_without_base_is_not_merged_on_a_gate_naming_no_tip(
    remote_branch: RemoteBranch,
) -> None:
    """d-20261220-0215-9598: an empty base and an unadvanced tip read as merged."""
    state, rec, git, _ = remote_branch
    repo, work = Path(rec.repo), Path(rec.remote_path)
    older = _git(repo, "rev-parse", "HEAD")
    _ = _git(work, "reset", "-q", "--hard", older)
    assert dispatch_worktree.for_mode("build", repo, DID, rec.division, rec.agent)
    lines = _collect_briefs(state, git, INFO)
    assert lines == [f"Remote dispatch {DID} on laptop returned no commits."]
    assert offload_return.load(state)[0].detail == "no commits"
    assert dispatch_worktree.load_worktrees(state)[0].status == "returned"


def test_reviewer_info_brief_mid_run_does_not_return_a_build(
    remote_branch: RemoteBranch,
) -> None:
    """d-20261220-0215-9598: a relayed reviewer note was taken as the worker result."""
    state, _, git, _ = remote_branch
    note = _remote_brief("b-20261220-0228-b487", "info", "review supports charter")
    note["title"] = "Independent review supports consolidation charter"
    fetched: list[str] = []

    def spy(argv: Sequence[str]) -> CommandResult:
        fetched.append(" ".join(argv))
        return git(argv)

    lines = _collect_briefs(state, spy, [note])
    assert lines == []
    assert fetched == []
    (kept,) = offload_return.load(state)
    assert (kept.status, kept.relayed) == ("active", ("b-20261220-0228-b487",))
    assert len(briefs.list_briefs(state_dir=state)) == 1


@pytest.mark.parametrize("collision", ["branch", "checkout", "changed-tip"])
def test_collection_preserves_existing_refs_and_requires_gate_tip(
    remote_branch: RemoteBranch, collision: str
) -> None:
    state, rec, git, tip = remote_branch
    repo, work = Path(rec.repo), Path(rec.remote_path)
    local = repo / ".worktrees" / f"dispatch-{DID}"
    branch = f"dispatch/{DID}"
    base = _git(repo, "rev-parse", "HEAD")
    if collision == "branch":
        _ = _git(repo, "branch", branch, base)
    elif collision == "checkout":
        _ = _git(repo, "fetch", str(work), branch)
        _ = _git(repo, "worktree", "add", "-b", "other", str(local), tip)
    else:
        _ = _commit(work, "more.txt", "after the gate")
    gate = [_remote_brief("b-20261213-1643-1109", "info", f"commit: {tip}")]
    (reason,) = _collect_briefs(state, git, gate)
    assert not reason.startswith("Returned")
    assert dispatch_worktree.load_worktrees(state) == []
    assert offload_return.load(state)[0].status == "active"
    assert _git(repo, "rev-parse", "HEAD") == base
    if collision == "branch":
        assert _git(repo, "rev-parse", branch) == base
    elif collision == "checkout":
        assert _git(local, "branch", "--show-current") == "other"
    else:
        assert not local.exists()

"""Tests for per-pane /tmp isolation, tracking, and tmp-guard cleanup."""

from __future__ import annotations

import json
import os
import shutil
import socket
import stat
import tempfile
import threading
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from agent_ops import (
    briefs,
    clean,
    dispatch_worker,
    oversee_herdr,
    pane_tmp,
    route_spawn,
    spawn,
)
from agent_ops.commands import NOT_FOUND, CommandResult

if TYPE_CHECKING:
    from collections.abc import Sequence


def _extract_env(cmd: Sequence[str]) -> dict[str, str]:
    pairs: dict[str, str] = {}
    for idx, tok in enumerate(cmd):
        if tok == "--env" and idx + 1 < len(cmd) and "=" in cmd[idx + 1]:
            key, val = cmd[idx + 1].split("=", 1)
            pairs[key] = val
    return pairs


def _res(**payload: object) -> CommandResult:
    return CommandResult(0, json.dumps({"result": payload}), "")


def _stub_herdr(
    replies: dict[tuple[str, str], CommandResult], calls: list[list[str]]
) -> dispatch_worker.Runner:
    defaults = {
        ("agent", "read"): CommandResult(0, "───\n> \n───\n", ""),
        ("agent", "get"): _res(agent={"agent_status": "working"}),
    }

    def run(args: Sequence[str]) -> CommandResult:
        cmd = list(args)
        calls.append(cmd)
        if len(cmd) < 2:
            return _res()
        key = (cmd[0], cmd[1])
        return replies.get(key, defaults.get(key, _res()))

    return run


def test_allocate_mode_0700_and_env_flags(tmp_path: Path) -> None:
    root = tmp_path / "agent-ops"
    slot = pane_tmp.allocate("Dispatch / Worker #1", tmp_root=root)
    assert slot.is_dir()
    assert slot.parent == root.resolve()
    assert stat.S_IMODE(slot.stat().st_mode) == 0o700
    assert stat.S_IMODE(root.stat().st_mode) == 0o700
    assert pane_tmp.env_flags(slot) == [
        *("--env", f"TMPDIR={slot}"),
        *("--env", f"AGENT_QUOTA_TMP_PARENT={slot}"),
        *("--env", f"AGENT_OPS_TMPDIR={slot}"),
    ]
    assert pane_tmp.allocate("Dispatch / Worker #1", tmp_root=root) != slot


def test_pane_tmpdir_leaves_room_for_pytest_socket() -> None:
    with tempfile.TemporaryDirectory(prefix="p", dir="/tmp") as root:
        slot = pane_tmp.allocate(
            "r-20261210-1135-5dc5-rollout-tests", tmp_root=Path(root)
        )
        path = slot / (
            "agent-codex-1234567/pytest-of-user/pytest-0/"
            "test_rollout_socket_listener0/seat.sock"
        )
        path.parent.mkdir(parents=True)
        with socket.socket(socket.AF_UNIX) as sock:
            sock.bind(str(path))
        assert path.is_socket()


def test_registry_atomic_flock_concurrent_and_finalize(tmp_path: Path) -> None:
    state, root = tmp_path / "state", tmp_path / "tmp"
    slots = [pane_tmp.allocate(f"w{i}", tmp_root=root) for i in range(6)]
    threads = [
        threading.Thread(
            target=pane_tmp.register,
            args=(f"w1:p{i}", slots[i]),
            kwargs={"state_dir": state},
        )
        for i in range(6)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=5.0)
    assert pane_tmp.load_registry(state_dir=state) == {
        f"w1:p{i}": str(slots[i]) for i in range(6)
    }
    unused = pane_tmp.allocate("failed-open", tmp_root=root)
    pane_tmp.finalize("", unused, state_dir=state)
    assert not unused.exists()


@pytest.mark.parametrize("source", ["state-env", "state-argument", "xdg", "home"])
def test_clean_private_state_skips_shared_orphans(
    source: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    shared = tmp_path / "shared"
    monkeypatch.setattr(pane_tmp, "DEFAULT_TMP_ROOT", shared)
    monkeypatch.delenv("AGENT_OPS_TMP_ROOT")
    foreign = pane_tmp.allocate(tmp_root=shared)
    state_arg = tmp_path / "private" if source == "state-argument" else None
    if source != "xdg":
        monkeypatch.delenv("XDG_STATE_HOME")
    if source == "home":
        monkeypatch.setenv("HOME", str(tmp_path / "home"))
    if source == "state-env":
        monkeypatch.setenv("AGENT_OPS_STATE_DIR", str(tmp_path / "private"))

    private_root = pane_tmp.resolve_state_dir(state_arg) / "pane-tmp"
    private = (
        pane_tmp.allocate(tmp_root=private_root) if state_arg else pane_tmp.allocate()
    )
    assert private.parent == private_root

    result = pane_tmp.clean_pane_tmpdirs(
        set(),
        pane_tmp.TmpCleanOptions(
            state_dir=state_arg, orphan_grace_s=0, guard=lambda _: True
        ),
    )
    assert foreign.is_dir()
    assert result.removed == (private,)
    assert not private.exists()


def test_clean_via_tmp_guard_removes_closed_and_orphans_retains_refused(
    tmp_path: Path,
) -> None:
    state, root = tmp_path / "state", tmp_path / "tmp"
    live_dir = pane_tmp.allocate("live", tmp_root=root)
    closed_ok = root / "legacy-pane-name-4pdwfjqm"
    closed_ok.mkdir(mode=0o700)
    closed_refused = pane_tmp.allocate("closed-refused", tmp_root=root)
    old_orphan = pane_tmp.allocate("old-orphan", tmp_root=root)
    fresh_orphan = pane_tmp.allocate("fresh-orphan", tmp_root=root)
    os.utime(old_orphan, (100.0, 100.0))
    for pid, d in (
        ("w1:p1", live_dir),
        ("w1:p2", closed_ok),
        ("w1:p3", closed_refused),
        ("w1:p4", root / "already-gone"),
    ):
        pane_tmp.register(pid, d, state_dir=state)

    seen_argv: list[list[str]] = []
    seen_records: list[dict[str, object]] = []

    def fake_quota(args: Sequence[str]) -> CommandResult:
        cmd = list(args)
        seen_argv.append(cmd)
        for line in Path(cmd[2]).read_text(encoding="ascii").splitlines():
            rec = json.loads(line)
            seen_records.append(rec)
            if Path(rec["path"]) != closed_refused:
                shutil.rmtree(Path(rec["path"]))
        return CommandResult(0, "tmp-guard (session): 2 removed, 1 refused\n", "")

    opts = pane_tmp.TmpCleanOptions(
        state_dir=state,
        tmp_root=root,
        now=fresh_orphan.stat().st_mtime + 10.0,
        orphan_grace_s=60.0,
        quota_runner=fake_quota,
        guard=lambda _: True,
    )
    res = pane_tmp.clean_pane_tmpdirs({"w1:p1"}, opts)
    assert seen_argv[0][:2] == ["tmp-guard", "apply"]
    assert seen_argv[0][3:] == ["--mode", "session"]
    assert {r["path"] for r in seen_records} == {
        str(closed_ok),
        str(closed_refused),
        str(old_orphan),
    }
    assert set(res.removed) == {closed_ok, old_orphan}
    assert res.retained == (closed_refused,)
    assert res.errors == ()
    assert live_dir.is_dir()
    assert fresh_orphan.is_dir()
    assert closed_refused.is_dir()
    assert not closed_ok.exists()
    assert not old_orphan.exists()
    assert pane_tmp.load_registry(state_dir=state) == {
        "w1:p1": str(live_dir),
        "w1:p3": str(closed_refused),
    }


def test_clean_dry_run_parses_guard_log_without_mutations(tmp_path: Path) -> None:
    state, root = tmp_path / "state", tmp_path / "tmp"
    d_ok = pane_tmp.allocate("ok", tmp_root=root)
    d_ref = pane_tmp.allocate("ref", tmp_root=root)
    pane_tmp.register("w1:p1", d_ok, state_dir=state)
    pane_tmp.register("w1:p2", d_ref, state_dir=state)
    guard_log = tmp_path / "guard-session.json"
    _ = guard_log.write_text(
        json.dumps(
            {
                "mode": "session",
                "outcomes": [
                    {
                        "path": str(d_ok),
                        "action": "would-remove",
                        "reason": "ok",
                        "bytes": 0,
                    },
                    {
                        "path": str(d_ref),
                        "action": "refused",
                        "reason": "open",
                        "bytes": 0,
                    },
                ],
            }
        ),
        encoding="utf-8",
    )

    def fake_quota(args: Sequence[str]) -> CommandResult:
        assert "--dry-run" in args
        return CommandResult(0, f"tmp-guard (session, dry run)\n{guard_log}\n", "")

    res = pane_tmp.clean_pane_tmpdirs(
        set(),
        pane_tmp.TmpCleanOptions(
            state, root, dry_run=True, quota_runner=fake_quota, guard=lambda _: True
        ),
    )
    assert res.removed == (d_ok,)
    assert res.retained == (d_ref,)
    assert d_ok.is_dir()
    assert pane_tmp.load_registry(state_dir=state) == {
        "w1:p1": str(d_ok),
        "w1:p2": str(d_ref),
    }


def test_clean_rmdir_fallback_when_agent_quota_missing(tmp_path: Path) -> None:
    state, root = tmp_path / "state", tmp_path / "tmp"
    empty_dir = pane_tmp.allocate("empty", tmp_root=root)
    busy_dir = pane_tmp.allocate("busy", tmp_root=root)
    _ = (busy_dir / "keep.txt").write_text("data", encoding="utf-8")
    pane_tmp.register("w1:p1", empty_dir, state_dir=state)
    pane_tmp.register("w1:p2", busy_dir, state_dir=state)

    def missing(_args: Sequence[str]) -> CommandResult:
        return CommandResult(NOT_FOUND, "", "agent-quota: not found")

    res = pane_tmp.clean_pane_tmpdirs(
        set(),
        pane_tmp.TmpCleanOptions(
            state, root, quota_runner=missing, guard=lambda _: True
        ),
    )
    assert res.removed == (empty_dir,)
    assert res.retained == (busy_dir,)
    assert not empty_dir.exists()
    assert (busy_dir / "keep.txt").is_file()
    assert pane_tmp.load_registry(state_dir=state) == {"w1:p2": str(busy_dir)}


def test_clean_from_herdr_fails_closed_when_pane_list_fails(tmp_path: Path) -> None:
    state, root = tmp_path / "state", tmp_path / "tmp"
    live_dir = pane_tmp.allocate("safe", tmp_root=root)
    pane_tmp.register("w1:p1", live_dir, state_dir=state)
    res = pane_tmp.clean_from_herdr(
        lambda _a: CommandResult(1, "", "down"),
        [],
        pane_tmp.TmpCleanOptions(state, root),
    )
    assert res.removed == ()
    assert live_dir.is_dir()
    assert pane_tmp.load_registry(state_dir=state) == {"w1:p1": str(live_dir)}


def _ledger_lock(slot: Path) -> Path:
    control = slot / "agent-codex-4007830/writing-python-1000/touch-control"
    control.mkdir(parents=True)
    lock = control / "ledger.lock"
    lock.touch()
    return lock


def _lock_refusing_guard(args: Sequence[str]) -> CommandResult:
    for line in Path(args[2]).read_text(encoding="ascii").splitlines():
        target = Path(json.loads(line)["path"])
        if not any(target.rglob("*.lock")):
            shutil.rmtree(target)
    return CommandResult(0, "tmp-guard (session)\n", "")


def test_clean_releases_stale_ledger_locks_so_closed_pane_dirs_go(
    tmp_path: Path,
) -> None:
    state, root, proc = tmp_path / "state", tmp_path / "tmp", tmp_path / "proc"
    proc.mkdir()
    live_dir = pane_tmp.allocate("live", tmp_root=root)
    closed_dir = pane_tmp.allocate("closed", tmp_root=root)
    live_lock = _ledger_lock(live_dir)
    _ = _ledger_lock(closed_dir)
    pane_tmp.register("w1:p1", live_dir, state_dir=state)
    pane_tmp.register("w1:p2", closed_dir, state_dir=state)
    opts = pane_tmp.TmpCleanOptions(
        state,
        root,
        quota_runner=_lock_refusing_guard,
        proc_root=proc,
        guard=lambda _: True,
    )
    res = pane_tmp.clean_pane_tmpdirs({"w1:p1"}, opts)
    assert res.removed == (closed_dir,)
    assert not closed_dir.exists()
    assert live_lock.is_file()
    assert pane_tmp.load_registry(state_dir=state) == {"w1:p1": str(live_dir)}


def test_clean_keeps_locks_while_a_process_still_uses_the_tmpdir(
    tmp_path: Path,
) -> None:
    state, root, proc = tmp_path / "state", tmp_path / "tmp", tmp_path / "proc"
    env_dir = pane_tmp.allocate("env-owner", tmp_root=root)
    fd_dir = pane_tmp.allocate("fd-owner", tmp_root=root)
    env_lock, fd_lock = _ledger_lock(env_dir), _ledger_lock(fd_dir)
    (proc / "1").mkdir(parents=True)
    _ = (proc / "1/environ").write_bytes(b"TMPDIR=" + os.fsencode(env_dir) + b"\0")
    (proc / "99/fd").mkdir(parents=True)
    (proc / "99/fd/3").symlink_to(fd_lock)
    pane_tmp.register("w1:p1", env_dir, state_dir=state)
    pane_tmp.register("w1:p2", fd_dir, state_dir=state)
    res = pane_tmp.clean_pane_tmpdirs(
        set(),
        pane_tmp.TmpCleanOptions(
            state,
            root,
            quota_runner=_lock_refusing_guard,
            proc_root=proc,
            guard=lambda _: True,
        ),
    )
    assert res.removed == ()
    assert env_lock.is_file()
    assert fd_lock.is_file()
    assert set(pane_tmp.load_registry(state_dir=state)) == {"w1:p1", "w1:p2"}


def _setup_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[Path, Path, Path]:
    state, root, repo = (
        tmp_path / "st/agent-ops",
        tmp_path / "tmp-root",
        tmp_path / "demo",
    )
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "st"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("AGENT_OPS_TMP_ROOT", str(root))
    (repo / ".git").mkdir(parents=True)
    return state, root, repo


def test_wiring_dispatch_and_clean(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, _, repo = _setup_env(tmp_path, monkeypatch)
    state = tmp_path / "dispatch-state"
    monkeypatch.setenv("AGENT_OPS_STATE_DIR", str(state))
    monkeypatch.delenv("AGENT_OPS_TMP_ROOT")
    monkeypatch.setattr(pane_tmp, "DEFAULT_TMP_ROOT", tmp_path / "shared")
    calls: list[list[str]] = []
    herdr = _stub_herdr(
        {
            ("workspace", "list"): _res(workspaces=[]),
            ("workspace", "create"): _res(
                root_pane={"workspace_id": "wD", "pane_id": "wD:p1"}
            ),
        },
        calls,
    )
    res = dispatch_worker.dispatch_worker(
        dispatch_worker.DispatchOptions(
            repo=str(repo), task="Check", mode="investigate"
        ),
        runner=herdr,
    )
    assert res.error == ""
    env = _extract_env(next(c for c in calls if c[:2] == ["workspace", "create"]))
    assert env["TMPDIR"] == env["AGENT_QUOTA_TMP_PARENT"] == env["AGENT_OPS_TMPDIR"]
    assert pane_tmp.load_registry(state_dir=state)["wD:p1"] == env["TMPDIR"]

    c_herdr = _stub_herdr(
        {
            ("workspace", "list"): _res(
                workspaces=[{"workspace_id": "wD", "label": "demo:ao"}]
            ),
            ("pane", "list"): _res(
                panes=[
                    {
                        "workspace_id": "wD",
                        "pane_id": "wD:p1",
                        "agent_status": "done",
                        "focused": False,
                    }
                ]
            ),
        },
        [],
    )
    held_res = clean.run_clean(clean.CleanOptions(), runner=c_herdr)
    assert held_res.closed_panes == ()
    assert held_res.held_panes == ("wD:p1",)
    _ = briefs.add_brief(
        briefs.BriefInput(
            res.division, "Done", "Check complete", "info", run_id=res.dispatch_id
        ),
    )
    c_res = clean.run_clean(clean.CleanOptions(), runner=c_herdr)
    assert c_res.closed_panes == ("wD:p1",)
    assert c_res.removed_tmpdirs == ()
    assert Path(env["TMPDIR"]).is_dir()
    assert pane_tmp.load_registry(state_dir=state)["wD:p1"] == env["TMPDIR"]


def test_wiring_oversee_route_and_spawn_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state, root, repo = _setup_env(tmp_path, monkeypatch)
    o_calls: list[list[str]] = []
    _, o_pane, _ = oversee_herdr.create_or_reopen(
        None,
        str(repo),
        _stub_herdr(
            {
                ("workspace", "create"): _res(
                    root_pane={"workspace_id": "wO", "pane_id": "wO:p1"}
                )
            },
            o_calls,
        ),
    )
    o_env = _extract_env(next(c for c in o_calls if c[:2] == ["workspace", "create"]))
    assert (
        o_env["TMPDIR"] == o_env["AGENT_QUOTA_TMP_PARENT"] == o_env["AGENT_OPS_TMPDIR"]
    )
    assert pane_tmp.load_registry(state_dir=state)[o_pane] == o_env["TMPDIR"]

    r_calls: list[list[str]] = []
    r_res = route_spawn.spawn_route(
        _stub_herdr(
            {
                ("workspace", "list"): _res(workspaces=[]),
                ("agent", "list"): _res(agents=[]),
                ("workspace", "create"): _res(
                    root_pane={"workspace_id": "wR", "pane_id": "wR:p1"}
                ),
            },
            r_calls,
        ),
        route_spawn.RouteSpec("r-1", "Test", "", repo, "claude"),
    )
    assert r_res.error == ""
    r_env = _extract_env(next(c for c in r_calls if c[:2] == ["workspace", "create"]))
    assert pane_tmp.load_registry(state_dir=state)["wR:p1"] == r_env["TMPDIR"]

    before = set(root.iterdir())
    with pytest.raises(spawn.SpawnError):
        _ = spawn._open_pane(
            lambda _a: CommandResult(1, "", "boom"), None, repo, repo, "r-fail", "u1"
        )
    assert set(root.iterdir()) == before

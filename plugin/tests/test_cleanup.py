from __future__ import annotations

import json
import os
import socket
import subprocess
import time
from contextlib import chdir
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING

from agent_ops import (
    cleanup,
    cleanup_live,
    cleanup_tmp,
    cleanup_tmp_evidence,
    cleanup_tmp_host,
    cleanup_worktrees,
    cli,
    host_config,
    pane_tmp,
    pane_tmp_locks,
)
from agent_ops.commands import make_runner

if TYPE_CHECKING:
    import pytest

from cleanup_state_helpers import aged as _aged
from cleanup_state_helpers import state as _state

_ORCH = (
    "AGENT_RUNS_UNIT",
    "AGENT_OPS_DISPATCH_ID",
    "AGENT_OPS_MODE",
    "AGENT_RUNS_MODE",
)


def _dead_pid() -> int:
    proc = subprocess.Popen(["true"])
    proc.wait()
    return proc.pid


def _git(repo: Path, *args: str) -> None:
    result = make_runner("git")(["-C", str(repo), *args])
    assert result.returncode == 0, result.stderr


def _init_repo(repo: Path, text: str = "base\n") -> None:
    repo.mkdir(parents=True)
    _git(repo, "init", "-q")
    _git(repo, "config", "user.name", "Test")
    _git(repo, "config", "user.email", "test@example.invalid")
    (repo / "README").write_text(text, encoding="utf-8")
    _git(repo, "add", "README")
    _git(repo, "commit", "-qm", text.strip())


def _land(repo: Path, name: str) -> Path:
    tree = repo / ".worktrees" / f"dispatch-{name}"
    _git(repo, "worktree", "add", "-b", f"dispatch/{name}", str(tree))
    (tree / "README").write_text(f"{name}\n", encoding="utf-8")
    _git(tree, "add", "README")
    _git(tree, "commit", "-qm", "landed")
    _git(repo, "merge", "--ff-only", f"dispatch/{name}")
    return tree


def _orch(monkeypatch: pytest.MonkeyPatch) -> None:
    for var in _ORCH:
        monkeypatch.delenv(var, raising=False)


def _sock(path: Path) -> None:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock, chdir(path.parent):
        sock.bind(path.name)


def test_host_toml_defaults_overrides_and_invalid(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("TMPDIR", str(tmp_path / "fast"))
    cfg = host_config.load_host_config()
    fast = tmp_path / "fast"
    assert cfg == host_config.HostConfig(fast_tmp=fast, tmp_root=cfg.tmp_root)
    expected = tmp_path / "config" / "agent-practice" / "host.toml"
    assert host_config.host_config_path() == expected
    expected.parent.mkdir(parents=True)
    expected.write_text("cleanup = [\n", encoding="utf-8")
    bad = host_config.load_host_config()
    assert (bad.state_retention_days, bad.fast_tmp) == (21.0, fast)
    repo, scr = tmp_path / "demo-repo", tmp_path / "scratch"
    repo.mkdir()
    expected.write_text(
        "[cleanup]\nstate_retention_days = 14\n"
        "host_session_retention_days = 28\nhost_sessions = true\n"
        f'[paths]\nfast_tmp = "{scr}"\nprojects = ["{repo}"]\n',
        encoding="utf-8",
    )
    over = host_config.load_host_config()
    want = host_config.HostConfig(14.0, 28.0, True, scr, scr / "agent-ops", (repo,))
    assert over == want


def test_dead_pid_tmp_removed_live_and_huge_kept(tmp_path: Path) -> None:
    root = tmp_path / "fast" / "agent-ops"
    root.mkdir(parents=True)
    dead, live = _dead_pid(), os.getpid()
    dead_dir = root / str(dead)
    dead_dir.mkdir()
    (dead_dir / f"{dead}.lock").write_text(str(dead), encoding="utf-8")
    _sock(dead_dir / f"{dead}.sock")
    live_lock = root / str(live) / f"{live}.lock"
    live_lock.parent.mkdir()
    live_lock.write_text(str(live), encoding="utf-8")
    top_lock = root / f"{dead}.lock"
    top_lock.write_text(str(dead), encoding="utf-8")
    _sock(root / f"{dead}.sock")
    huge = root / f"{10**20}.lock"
    huge.write_text("1", encoding="utf-8")
    preview = cleanup_tmp.clean_dead_tmp(root, dry_run=True)
    assert (dead_dir.exists(), bool(preview.removed)) == (True, True)
    cleanup_tmp.clean_dead_tmp(root, dry_run=False)
    got = [
        p.exists() for p in (dead_dir, top_lock, root / f"{dead}.sock", live_lock, huge)
    ]
    assert got == [False, False, False, True, True]


def test_host_tmp_cli_holds_panes_until_opted_in(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _orch(monkeypatch)
    state, fast = _state(tmp_path, monkeypatch), tmp_path / "fast"
    root = fast / "agent-ops"
    pane = root / "ab1d2f3h"
    session = pane / f"agent-codex-{_dead_pid()}"
    session.mkdir(parents=True)
    lock = session / "ledger.lock"
    _ = lock.touch()
    orphan = root / "d-20261214-0424-77e2-abc123"
    orphan.mkdir()
    live_flat, closed_flat, unref_flat = (
        root / "4atl4ib0",
        root / "13oqkbrl",
        root / "2x34dd_c",
    )
    for slot in (live_flat, closed_flat, unref_flat):
        slot.mkdir()
        _ = (slot / "scratch.txt").write_text("x\n", encoding="utf-8")
    pane_tmp.register("w:p", pane, state_dir=state)
    pane_tmp.register("w1:live", live_flat, state_dir=state)
    pane_tmp.register("w1:dead", closed_flat, state_dir=state)
    opts = pane_tmp.TmpCleanOptions(state, root, now=time.time() + 7200)
    held = pane_tmp.clean_pane_tmpdirs({"w1:live"}, opts)
    assert set(held.retained) == {pane, orphan, closed_flat, unref_flat}
    assert lock.exists()
    reg = pane_tmp.load_registry(state_dir=state)
    assert reg == {
        "w:p": str(pane),
        "w1:live": str(live_flat),
        "w1:dead": str(closed_flat),
    }
    config = tmp_path / "host.toml"
    base = f'[fast_tmp]\npath = "{fast}"\n'
    _ = config.write_text(base, encoding="utf-8")
    monkeypatch.setenv("AGENT_OPS_TMP_ROOT", str(root))
    scratch = tmp_path / "clean-scratch"
    _ = scratch.write_text('#!/bin/sh\ntest "$1" = --apply\n', encoding="utf-8")
    scratch.chmod(0o700)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    args = ["host-clean", "--config", str(config), "--apply", "--json", "--no-fetch"]
    assert cli.main(args) == 0
    report = json.loads(capsys.readouterr().out)
    want_held = {str(p) for p in (pane, orphan, live_flat, closed_flat, unref_flat)}
    assert (report["tmp"], set(report["tmp_retained"])) == ([], want_held)
    _ = config.write_text(
        base + "[cleanup]\nremove_pane_tmp = true\n", encoding="utf-8"
    )
    future = SimpleNamespace(time=lambda: time.time() + 7200)
    monkeypatch.setattr(cleanup_tmp, "time", future)
    live_h = cleanup_live.LiveHerdr((), frozenset({"w1:live"}), frozenset())
    monkeypatch.setattr(cleanup_live, "live_herdr", lambda *_: live_h)
    monkeypatch.setattr(pane_tmp_locks, "scan_processes", lambda **_: None)
    assert cli.main(args) == 0
    assert (lock.exists(), orphan.is_dir()) == (True, True)
    monkeypatch.setattr(cleanup_tmp_evidence, "unreferenced", lambda _: True)
    assert cli.main(args) == 0
    state_after = [
        p.exists() for p in (pane, orphan, closed_flat, unref_flat, live_flat)
    ]
    assert state_after == [False, False, False, False, True]


def test_tmp_guard_keeps_recent_changes_and_untrusted_git(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source, fast = tmp_path / "source", tmp_path / "fast"
    _init_repo(source)
    _git(source, "branch", "-M", "master")
    fast.mkdir()
    clone = fast / "aop.abcd12"
    _git(fast, "clone", "--quiet", "--no-hardlinks", str(source), str(clone))
    monkeypatch.setattr(cleanup_tmp_evidence, "unreferenced", lambda _: True)
    host = host_config.HostConfig(
        fast_tmp=fast, tmp_root=fast / "agent-ops", projects=(source,)
    )
    assert cleanup_tmp_host.clean_host_tmp(host, dry_run=False).retained == (clone,)
    future = SimpleNamespace(time=lambda: time.time() + 7200)
    monkeypatch.setattr(cleanup_tmp_host, "time", future)
    assert cleanup_tmp_host.clean_host_tmp(host, dry_run=True).removed == (clone,)
    _ = (clone / "README").write_text("uncommitted\n", encoding="utf-8")
    assert cleanup_tmp_host.clean_host_tmp(host, dry_run=False).retained == (clone,)
    _git(clone, "restore", "README")
    scratch = fast / "aop.scrat1"
    fixture = scratch / "pytest-0" / "repo"
    _init_repo(fixture, "fixture\n")
    _ = (fixture / "dirty.txt").write_text("untracked\n", encoding="utf-8")
    _git(fixture, "worktree", "add", "-b", "wt", str(scratch / "pytest-0" / "wt"))
    unpushed, stripped = fast / "aop.unpus1", fast / "aop.strip1"
    for dst, drop_remote in ((unpushed, False), (stripped, True)):
        _git(fast, "clone", "--quiet", "--no-hardlinks", str(source), str(dst))
        if drop_remote:
            _git(dst, "remote", "remove", "origin")
        _ = (dst / "README").write_text("local work\n", encoding="utf-8")
        _git(dst, "-c", "user.name=T", "-c", "user.email=t@e", "commit", "-qam", "loc")
    res = cleanup_tmp_host.clean_host_tmp(host, dry_run=False)
    assert (set(res.removed), set(res.retained)) == (
        {clone, scratch},
        {unpushed, stripped},
    )
    assert [p.exists() for p in (scratch, unpushed, stripped)] == [False, True, True]
    _git(fast, "clone", "--quiet", "--no-hardlinks", str(source), str(clone))
    _git(source, "update-ref", "-d", "refs/heads/master")
    assert clone in cleanup_tmp_host.clean_host_tmp(host, dry_run=False).retained


def test_strict_tmp_process_evidence(tmp_path: Path) -> None:
    pid = tmp_path / "1"
    (pid / "fd").mkdir(parents=True)
    for name in ("cwd", "root", "exe", "fd/1"):
        (pid / name).symlink_to(tmp_path / name.replace("/", "-"))
    for name, value in (
        ("environ", b"TMPDIR=/td\0TMP=/tt\0TEMP=/te\0AGENT_OPS_TMPDIR=/ta\0"),
        ("cmdline", b"prog\0--data=/arg/file\0"),
        ("maps", b"1-2 r--p 0 00:00 1 /mapped/file\n"),
    ):
        _ = (pid / name).write_bytes(value)
    used = pane_tmp_locks.scan_processes(tmp_path, strict=True)
    assert used is not None
    assert all(used.uses(tmp_path / s) for s in ("cwd", "root", "exe", "fd-1"))
    want = {"/td", "/tt", "/te", "/ta", "/arg/file", "/mapped/file"}
    assert {str(p) for p in used.paths} >= want
    (pid / "maps").unlink()
    assert pane_tmp_locks.scan_processes(tmp_path, strict=True) is None
    assert pane_tmp_locks.scan_processes(tmp_path) is not None


def test_strict_scan_skips_zombies_other_uid_and_nondumpable_daemons(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _make_live(pid_name: str, target: Path) -> Path:
        pid = tmp_path / pid_name
        (pid / "fd").mkdir(parents=True)
        for name in ("cwd", "root", "exe", "fd/1"):
            (pid / name).symlink_to(target)
        (pid / "environ").write_bytes(b"")
        (pid / "cmdline").write_bytes(b"live\0")
        (pid / "maps").write_bytes(b"")
        (pid / "stat").write_bytes(f"{pid_name} (live) S 1 1\n".encode())
        return pid

    _make_live("10", tmp_path / "live")

    # (a) Defunct/dead zombies (Z and X) missing maps/cwd are skipped.
    for pid_name, state in (("11", b"Z"), ("12", b"X")):
        zpid = tmp_path / pid_name
        zpid.mkdir()
        (zpid / "stat").write_bytes(
            f"{pid_name} (defunct proc) ".encode() + state + b" 1 1\n"
        )

    # (b) Other-UID process raising PermissionError is skipped.
    other = tmp_path / "13"
    other.mkdir()
    (other / "cwd").symlink_to(tmp_path / "other")

    # (c1) Non-dumpable same-UID process with root-owned cwd records cmdline.
    nondump = tmp_path / "14"
    nondump.mkdir()
    (nondump / "cwd").symlink_to(tmp_path / "nondump")
    (nondump / "cmdline").write_bytes(b"/usr/bin/helper\0--root=/nd/path\0")
    (nondump / "comm").write_bytes(b"helper\n")

    # (c2) Known non-pane daemons with same-UID PermissionError record cmdline.
    for idx, daemon in enumerate((b"systemd", b"(sd-pam)", b"seat-agent-proxy"), 15):
        dpid = tmp_path / str(idx)
        dpid.mkdir()
        (dpid / "cwd").symlink_to(tmp_path / f"daemon-{idx}")
        (dpid / "cmdline").write_bytes(daemon + b"\0--dir=/d/" + daemon + b"\0")
        (dpid / "comm").write_bytes(daemon + b"\n")

    real_readlink = Path.readlink
    real_stat = Path.stat
    real_lstat = Path.lstat
    uid = os.getuid()

    def fake_readlink(self: Path) -> Path:
        if self.parent.name == "12":
            raise ProcessLookupError("no such process")
        if self.parent.name in {"13", "14", "15", "16", "17", "18"}:
            raise PermissionError("denied")
        return real_readlink(self)

    def fake_stat(
        self: Path, *, follow_symlinks: bool = True
    ) -> os.stat_result | SimpleNamespace:
        if self.name == "13":
            return SimpleNamespace(st_uid=uid + 1)
        return real_stat(self, follow_symlinks=follow_symlinks)

    def fake_lstat(self: Path) -> os.stat_result | SimpleNamespace:
        if self.parent.name == "14" and self.name == "cwd":
            return SimpleNamespace(st_uid=0)
        return real_lstat(self)

    monkeypatch.setattr(Path, "readlink", fake_readlink)
    monkeypatch.setattr(Path, "stat", fake_stat)
    monkeypatch.setattr(Path, "lstat", fake_lstat)

    used = pane_tmp_locks.scan_processes(tmp_path, strict=True)
    assert used is not None
    assert used.uses(tmp_path / "live")
    assert b"--root=/nd/path" in used.argv
    assert b"--dir=/d/systemd" in used.argv
    assert b"--dir=/d/(sd-pam)" in used.argv
    assert b"--dir=/d/seat-agent-proxy" in used.argv

    # Live dumpable same-UID process with unexpected PermissionError fails closed.
    unexpected = tmp_path / "18"
    unexpected.mkdir()
    (unexpected / "cwd").symlink_to(tmp_path / "unexpected")
    (unexpected / "comm").write_bytes(b"python3\n")
    assert pane_tmp_locks.scan_processes(tmp_path, strict=True) is None


def test_bound_relative_socket_holds_candidate(tmp_path: Path) -> None:
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock, chdir(candidate):
        sock.bind("live.sock")
        assert not cleanup_tmp_evidence._sockets_clear(candidate)
    assert cleanup_tmp_evidence._sockets_clear(candidate)


def test_worktrees_refuse_dirty_unmerged_active_and_reap_merged(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    _init_repo(repo)
    dirty, unmerged = (
        repo / ".worktrees" / "dispatch-d-dirty",
        repo / ".worktrees" / "dispatch-d-open",
    )
    _git(repo, "worktree", "add", "-b", "dispatch/d-dirty", str(dirty))
    _git(repo, "worktree", "add", "-b", "dispatch/d-open", str(unmerged))
    (dirty / "README").write_text("dirty\n", encoding="utf-8")
    (unmerged / "extra").write_text("ahead\n", encoding="utf-8")
    _git(unmerged, "add", "extra")
    _git(unmerged, "commit", "-qm", "unmerged")
    git, reap = make_runner("git"), cleanup_worktrees.reap_dispatch_worktrees
    preview = reap((repo,), apply=False, active_ids=frozenset(), git=git)
    refused = reap((repo,), apply=True, active_ids=frozenset(), git=git)
    assert (dirty.exists(), unmerged.exists()) == (True, True)
    assert "d-dirty: dirty" in preview.refused
    assert {"d-dirty: dirty", "d-open: unmerged"} <= set(refused.refused)
    live = _land(repo, "d-live")
    held = reap((repo,), apply=True, active_ids=frozenset({"d-live"}), git=git)
    assert (live.exists(), held.reaped) == (True, ())
    _git(repo, "branch", "side")
    merged = _land(repo, "d-merged")
    _git(repo, "checkout", "-q", "side")
    dry = reap((repo,), apply=False, active_ids=frozenset(), git=git)
    assert (merged.exists(), bool(dry.reaped)) == (True, True)
    applied = reap((repo,), apply=True, active_ids=frozenset(), git=git)
    branches = git(["-C", str(repo), "branch", "--list", "dispatch/d-merged"])
    assert (merged.exists(), branches.stdout.strip(), bool(applied.reaped)) == (
        False,
        "",
        True,
    )


def test_cli_cleanup_preview_apply_and_dry_run_wins(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _orch(monkeypatch)
    root = _state(tmp_path, monkeypatch)
    prompt = _aged(root / "prompts" / "old.md", "old prompt\n")
    g_base = ["garden", "--json", "--repos", str(tmp_path)]
    assert cli.main(g_base) == 0
    assert (
        json.loads(capsys.readouterr().out)["cleanup"]["dry_run"],
        prompt.exists(),
    ) == (True, True)
    assert cli.main(["clean", "--keep-done"]) == 0
    assert "cleanup (dry-run)" in capsys.readouterr().out
    assert cli.main(["garden", "--apply", "--dry-run", *g_base[1:]]) == 0
    assert json.loads(capsys.readouterr().out)["cleanup"]["dry_run"] is True
    assert cli.main(["clean", "--keep-done", "--apply", "--dry-run"]) == 0
    assert ("cleanup (dry-run)" in capsys.readouterr().out, prompt.exists()) == (
        True,
        True,
    )
    assert cli.main(["garden", "--apply", *g_base[1:]]) == 0
    assert (
        json.loads(capsys.readouterr().out)["cleanup"]["dry_run"],
        prompt.exists(),
    ) == (False, False)
    prompt = _aged(root / "prompts" / "old.md", "old prompt\n")
    assert cli.main(["clean", "--keep-done", "--apply"]) == 0
    applied = capsys.readouterr().out
    assert ("cleanup:" in applied, "cleanup (dry-run)" in applied, prompt.exists()) == (
        True,
        False,
        False,
    )


def test_host_toml_enables_host_sessions_on_garden_apply(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    home, config_home = tmp_path / "home", tmp_path / "config"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(config_home))
    path = config_home / "agent-practice" / "host.toml"
    path.parent.mkdir(parents=True)
    path.write_text("[cleanup]\nhost_sessions = true\n", encoding="utf-8")
    old = _aged(home / ".claude" / "projects" / "old.jsonl", "old\n")
    assert cli.main(["garden", "--apply", "--json", "--repos", str(tmp_path)]) == 0
    assert json.loads(capsys.readouterr().out)["cleanup"]["host_sessions_removed"] >= 1
    assert not old.exists()


def test_default_tmp_root_ignores_pane_tmpdir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pane_tmp, shared = tmp_path / "pane", tmp_path / "shared-root"
    monkeypatch.setenv("TMPDIR", str(pane_tmp))
    monkeypatch.setenv("AGENT_OPS_TMP_ROOT", str(shared))
    dead = _dead_pid()
    lock, pane_lock = shared / f"{dead}.lock", pane_tmp / "agent-ops" / f"{dead}.lock"
    for p in (lock, pane_lock):
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(str(dead), encoding="utf-8")
    res = cleanup.run_cleanup(cleanup.CleanupOptions(dry_run=False, apply=True))
    assert (res.tmp_removed >= 1, lock.exists(), pane_lock.exists()) == (
        True,
        False,
        True,
    )


def test_active_dispatch_handoff_and_unreadable_store_are_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _state(tmp_path, monkeypatch)
    dispatch = _aged(root / "dispatches" / "d-live.json", '{"dispatch_id":"d-live"}\n')
    note = _aged(root / "prompts" / "handoff-ovr-sm.md", "keep\n")
    row = {
        "dispatch_id": "d-live",
        "repo": str(tmp_path),
        "worktree": str(tmp_path / "wt"),
    }
    store = {
        **row,
        "branch": "dispatch/d-live",
        "base_commit": "abc",
        "created_at": 1.0,
        "status": "active",
    }
    (root / "dispatch-worktrees.json").write_text(json.dumps([store]), encoding="utf-8")
    opt = cleanup.CleanupOptions(dry_run=False, apply=True, state_dir=root)
    cleanup.run_cleanup(opt)
    assert (dispatch.exists(), note.exists()) == (True, True)
    (root / "dispatch-worktrees.json").write_bytes(b"\xff")
    repo = tmp_path / "repo"
    _init_repo(repo)
    tree = _land(repo, "d-merged")
    config = tmp_path / "config" / "agent-practice" / "host.toml"
    config.parent.mkdir(parents=True)
    config.write_text(f'[paths]\nprojects = ["{repo}"]\n', encoding="utf-8")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    assert cli.main(["garden", "--json", "--repos", str(tmp_path)]) == 0
    result = cleanup.run_cleanup(opt)
    assert (tree.exists(), "d-merged" in result.worktrees_reaped) == (True, False)


def test_garden_apply_refuses_worker_sessions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("AGENT_OPS_DISPATCH_ID", "d-worker")
    prompt = _aged(_state(tmp_path, monkeypatch) / "prompts" / "old.md", "old\n")
    assert cli.main(["garden", "--apply", "--json", "--repos", str(tmp_path)]) == 1
    msg = "worker sessions cannot run orchestration commands"
    assert (msg in capsys.readouterr().err, prompt.exists()) == (True, True)


def test_append_markdown_groups_top_five_refusal_reasons() -> None:
    empty, head = cleanup.CleanupResult(dry_run=True), "# D\n\n## Cleanup\n\n"
    assert cleanup.append_markdown("# D\n", empty) == f"{head}{empty.summary_line()}\n"
    items = (("unmerged", 3), ("locked", 4), ("dirty", 5), ("active", 6))
    refused = (
        "x: merge hold",
        *("store unreadable",) * 2,
        *(f"{r}{i}: {r}" for r, n in items for i in range(n)),
    )
    res = cleanup.CleanupResult(dry_run=True, worktrees_refused=refused)
    want = "refused: 6 active, 5 dirty, 4 locked, 3 unmerged, 2 store unreadable"
    out = cleanup.append_markdown("# D\n", res)
    assert out == f"{head}{res.summary_line()}\n{want}\n"
    assert res.to_dict()["worktrees_refused"] == list(refused)
    assert "refused:" not in res.summary_line()


def test_pane_guard_caches_herdr_and_process_scans_across_candidates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, state = tmp_path / "tmp", tmp_path / "state"
    root.mkdir()
    state.mkdir()
    dirs = [root / f"slot{i:04d}" for i in range(6)]
    for d in dirs:
        d.mkdir()
    host = host_config.HostConfig(
        fast_tmp=tmp_path, tmp_root=root, remove_pane_tmp=True
    )
    herdr_calls, proc_calls = 0, 0
    scan_res: list[pane_tmp_locks.ProcUse | None] = [None]

    def fake_live(
        _runner: object, closed: frozenset[str] = frozenset()
    ) -> cleanup_live.LiveHerdr:
        nonlocal herdr_calls
        herdr_calls += 1
        live = frozenset({"w1:p1"}) - closed
        return cleanup_live.LiveHerdr((), live, frozenset())

    def fake_scan(*_args: object, **_kw: object) -> pane_tmp_locks.ProcUse | None:
        nonlocal proc_calls
        proc_calls += 1
        return scan_res[0]

    monkeypatch.setattr(cleanup_live, "live_herdr", fake_live)
    monkeypatch.setattr(pane_tmp_locks, "scan_processes", fake_scan)
    snap = cleanup_live.HerdrSnapshot(
        panes=[{"pane_id": "w1:p1", "cwd": str(dirs[0])}], agents=[]
    )
    guard = cleanup_tmp.pane_guard(
        state, config=host, now=time.time() + 7200, snap=snap
    )
    assert not any(guard(d) for d in dirs)
    assert (herdr_calls, proc_calls) == (0, 1)

    scan_res[0] = pane_tmp_locks.ProcUse()
    guard_closed = cleanup_tmp.pane_guard(
        state,
        config=host,
        now=time.time() + 7200,
        snap=snap,
        closed_panes=frozenset({"w1:p1"}),
    )
    assert guard_closed(dirs[0]) is True

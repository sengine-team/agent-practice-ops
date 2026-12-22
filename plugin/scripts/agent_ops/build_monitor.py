"""Per-dispatch Linux build observation, independent of dispatch integration."""

from __future__ import annotations

import fcntl
import json
import os
import stat
import sys
import time
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops.jsontypes import JsonObject

if TYPE_CHECKING:
    from collections.abc import Generator

from agent_ops import build_probes
from agent_ops.build_probes import Budget as Budget
from agent_ops.build_probes import process_stat as _stat
from agent_ops.build_sampling import gone as _gone
from agent_ops.build_sampling import register as register
from agent_ops.build_sampling import save as _save
from agent_ops.build_watch_actions import WatchState as _WatchState
from agent_ops.build_watch_actions import run_build as _run
from agent_ops.build_watch_actions import sample_watch as _sample
from agent_ops.build_watches import INVALID as _INVALID
from agent_ops.build_watches import LEGACY as _LEGACY
from agent_ops.build_watches import Arguments as Arguments
from agent_ops.build_watches import Lookup as Lookup
from agent_ops.build_watches import load_watch as _watch
from agent_ops.build_watches import provision_watch as _provision
from agent_ops.build_watches import read_watch as _read
from agent_ops.build_watches import stalls as stalls
from agent_ops.build_watches import target as _target
from agent_ops.build_watches import watch_view as _view
from agent_ops.build_watches import watches as _watches


def _slot(action: str, path: Path) -> JsonObject:
    if action == "run" and not os.path.lexists(path):
        return JsonObject(
            dispatch=os.environ.get("AGENT_OPS_DISPATCH_ID", ""),
            worktree=str(Path.cwd().resolve()),
            status="unregistered",
        )
    return _watch(path)


def _record_notice(action: str, path: Path, slot: JsonObject, budget: Budget) -> None:
    notice = slot.get("notice")
    if (
        action == "sample"
        and isinstance(notice, JsonObject)
        and notice.get("state") == "pending"
    ):
        notice["state"] = "recorded"
        _save(path, slot, budget)


def _locked(args: Arguments, path: Path, lookup: Lookup, budget: Budget) -> list[str]:
    action = args.build_action
    if action == "provision":
        return _provision(args, path, lookup, budget)
    slot = _slot(action, path)
    _record_notice(action, path, slot, budget)
    dispatch, worktree = str(slot["dispatch"]), str(slot["worktree"])
    lifecycle = lookup(dispatch, worktree, budget.deadline)
    boot = budget.read(build_probes.PROC / "sys/kernel/random/boot_id").strip()
    same_boot = bool(boot) and slot.get("boot") == boot
    if action == "show":
        if args.build_dispatch != dispatch:
            raise ValueError("dispatch does not match watch")
        print(json.dumps(_view(slot, lifecycle, same_boot)))
        return []
    if action == "sample":
        return _sample(path, slot, _WatchState(lifecycle, boot, same_boot), budget)
    return _run(args, path, slot, _WatchState(lifecycle, boot, same_boot), budget)


def _sample_all(args: Arguments, state: Path, lookup: Lookup, deadline: float) -> int:
    failed = False
    for path in _watches(state):
        if time.monotonic() >= deadline:
            print("build-progress sampling deadline reached", file=sys.stderr)
            return 1
        try:
            with _observer_lock(path):
                _ = _locked(args, path, lookup, Budget(deadline))
        except (BlockingIOError, FileNotFoundError):
            continue
        except _INVALID as exc:
            print(f"build-progress unavailable for {path.name}: {exc}", file=sys.stderr)
            failed = True
    return int(failed)


def command(args: Arguments, state: Path, lookup: Lookup) -> int:
    """Use independent locks for registration, sampling and display."""
    budget = Budget(time.monotonic() + 3)
    try:
        if args.build_action == "sample":
            return _sample_all(args, state, lookup, budget.deadline)
        dispatch = (
            os.environ.get("AGENT_OPS_DISPATCH_ID", "")
            if args.build_action == "run"
            else args.build_dispatch
        )
        path = _target(state, dispatch)
        shared = args.build_action == "show"
        if not shared:
            state.mkdir(mode=0o700, parents=True, exist_ok=True)
        with _observer_lock(path, shared=shared):
            argv = _locked(args, path, lookup, budget)
        if argv:
            os.execvp(argv[0], argv)
    except _INVALID as exc:
        print(f"build-progress unavailable: {exc}", file=sys.stderr)
        return 1
    return 0


@contextmanager
def _observer_lock(path: Path, *, shared: bool = False) -> Generator[None]:
    fd = os.open(
        path.with_suffix(".lock"),
        (os.O_RDONLY if shared else os.O_CREAT | os.O_RDWR)
        | os.O_NOFOLLOW
        | os.O_NONBLOCK,
        0o600,
    )
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError("invalid observation lock")
        fcntl.flock(fd, (fcntl.LOCK_SH if shared else fcntl.LOCK_EX) | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


def _observe(path: Path, repo: Path, lookup: Lookup) -> str:
    dispatch = os.environ.get("AGENT_OPS_DISPATCH_ID")
    if not dispatch:
        return ""
    budget = Budget(time.monotonic() + 0.5)
    worktree = str(repo.resolve(strict=True))
    if lookup(dispatch, worktree, budget.deadline) != "active":
        return ""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with _observer_lock(path):
        boot = budget.read(build_probes.PROC / "sys/kernel/random/boot_id").strip()
        if not boot:
            return ""
        if os.path.lexists(path):
            old = _watch(path)
            if not old.get("auto_verify") or (
                old.get("boot") == boot and not _gone(old, budget)
            ):
                return ""
        root = _stat(os.getpid(), budget)[0]
        token = f"{root.pid}:{root.start_ticks}:{time.monotonic_ns()}"
        _save(
            path,
            JsonObject(
                dispatch=dispatch,
                worktree=worktree,
                root=root,
                members=[root],
                boot=boot,
                probes=[".coverage", ".pytest_cache/v/cache/nodeids"],
                quiet_seconds=1800,
                status="unknown",
                auto_verify=token,
            ),
            budget,
        )
        return token


@contextmanager
def observe_verification(repo: Path, state: Path, lookup: Lookup) -> Generator[None]:
    """A busy observer must never block verification or alter its outcome."""
    path = state / _LEGACY
    token = ""
    with suppress(
        OSError,
        ValueError,
        TypeError,
        KeyError,
        IndexError,
        RecursionError,
        RuntimeError,
    ):
        path = _target(state, os.environ.get("AGENT_OPS_DISPATCH_ID", ""))
        token = _observe(path, repo, lookup)
    try:
        yield
    finally:
        if token:
            with (
                suppress(OSError, ValueError, TypeError, RecursionError),
                _observer_lock(path),
            ):
                if _read(path).get("auto_verify") == token:
                    path.unlink()

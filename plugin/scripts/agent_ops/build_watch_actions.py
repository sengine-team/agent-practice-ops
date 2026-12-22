"""Build watch actions."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops.build_probes import Budget
from agent_ops.build_probes import parse_probes as _probes
from agent_ops.build_probes import process_stat as _stat
from agent_ops.build_sampling import gone as _gone
from agent_ops.build_sampling import save as _save
from agent_ops.build_sampling import tick as _tick
from agent_ops.jsontypes import JsonObject

if TYPE_CHECKING:
    from agent_ops.build_watches import Arguments


@dataclass(frozen=True)
class WatchState:
    lifecycle: str
    boot: str
    same_boot: bool


def sample_watch(
    path: Path,
    slot: JsonObject,
    watch: WatchState,
    budget: Budget,
) -> list[str]:
    lifecycle, boot, same_boot = watch.lifecycle, watch.boot, watch.same_boot
    if slot["status"] in ("exited", "unregistered"):
        return []
    if slot.get("auto_verify") and (
        lifecycle == "inactive" or (boot and not same_boot)
    ):
        path.unlink()
        return []
    if lifecycle != "active" or not same_boot:
        if slot["status"] == "unknown" and "sample" not in slot:
            return []
        _ = slot.pop("sample", None)
        slot["status"] = "unknown"
        _save(path, slot, budget)
        return []
    _tick(slot, path, budget)
    if slot.get("auto_verify") and slot["status"] == "exited":
        path.unlink()
    return []


def run_build(
    args: Arguments,
    path: Path,
    slot: JsonObject,
    watch: WatchState,
    budget: Budget,
) -> list[str]:
    lifecycle, boot, same_boot = watch.lifecycle, watch.boot, watch.same_boot
    dispatch, worktree = str(slot["dispatch"]), str(slot["worktree"])
    notice = slot.get("notice")
    argv = args.build_argv
    if argv[:1] == ["--"]:
        argv = argv[1:]
    active = dispatch and boot and lifecycle == "active"
    if (
        not argv
        or not active
        or dispatch != os.environ.get("AGENT_OPS_DISPATCH_ID")
        or worktree != str(Path.cwd().resolve())
        or args.quiet_seconds < 1800
    ):
        raise ValueError(
            "requires active selected dispatch, worktree, quiet interval >= 1800 and command"
        )
    initial = slot["status"] == "unregistered" and set(slot) == {
        "dispatch",
        "worktree",
        "status",
    }
    if not initial and not (
        same_boot and slot["status"] == "exited" and _gone(slot, budget)
    ):
        raise ValueError("previous build still live or exit uncertain")
    root = _stat(os.getpid(), budget)[0]
    new = JsonObject(
        dispatch=dispatch,
        worktree=worktree,
        root=root,
        members=[root],
        boot=boot,
        probes=_probes(args.probe),
        quiet_seconds=args.quiet_seconds,
        status="unknown",
    )
    if notice is not None:
        new["notice"] = notice
    _save(path, new, budget)
    return argv

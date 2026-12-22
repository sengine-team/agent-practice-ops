"""Build sampling."""

from __future__ import annotations

import argparse
import json
import os
import tempfile
import time
from pathlib import Path

from agent_ops import host_os
from agent_ops.build_probes import Budget
from agent_ops.build_probes import parse_list as _list
from agent_ops.build_probes import parse_probes as _probes
from agent_ops.build_probes import probe_files as _files
from agent_ops.build_probes import process_stat as _stat
from agent_ops.build_probes import process_tree as _tree
from agent_ops.build_progress import (
    Assessment,
    CpuTicks,
    FileMetadata,
    Observation,
    ProcessIdentity,
    evaluate,
)
from agent_ops.jsontypes import JsonObject

LIMIT = 16384


def _numbers(value: object) -> list[int]:
    return [int(str(n)) for n in _list(value)]


def _prior(slot: JsonObject, root: ProcessIdentity) -> Assessment | None:
    sample = slot.get("sample")
    if not isinstance(sample, JsonObject):
        return None
    files = sample["files"]
    if not isinstance(files, JsonObject):
        return None
    cpu = {
        ProcessIdentity(pid, start): CpuTicks(u, s)
        for pid, start, u, s in map(_numbers, _list(sample["cpu"]))
    }
    observation = Observation(
        root=root,
        boot_id=str(slot["boot"]),
        worktree=str(slot["worktree"]),
        tree="live",
        monotonic_ns=int(str(sample["mono"])),
        boottime_ns=int(str(sample["uptime"])),
        wall_ns=int(str(sample["wall"])),
        cpu=cpu,
        files={k: FileMetadata(*_numbers(v)) if v else None for k, v in files.items()},
        cpu_complete=sample["cpu_ok"] is True,
        files_complete=sample["files_ok"] is True,
    )
    since = sample.get("since")
    return Assessment(
        observation=observation,
        status="stalled" if slot.get("status") == "stalled" else "quiet",
        quiet_since_ns=since if isinstance(since, int) else None,
    )


def save(path: Path, slot: JsonObject, budget: Budget) -> None:
    budget.check()
    raw = json.dumps(slot, separators=(",", ":")).encode()
    if len(raw) > LIMIT:
        raise ValueError("oversize heartbeat")
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temp = Path(stream.name)
        try:
            _ = stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
            budget.check()
            temp.replace(path)
            fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        finally:
            temp.unlink(missing_ok=True)


def register(parser: argparse.ArgumentParser) -> None:
    actions = parser.add_subparsers(dest="build_action", required=True)
    provision = actions.add_parser("provision")
    _ = provision.add_argument("build_dispatch")
    _ = provision.add_argument("build_worktree", type=Path)
    run = actions.add_parser("run")
    _ = run.add_argument("--probe", action="append", required=True)
    _ = run.add_argument("--quiet-seconds", type=int, default=1800)
    _ = run.add_argument("build_argv", nargs=argparse.REMAINDER)
    _ = actions.add_parser("sample")
    _ = actions.add_parser("show").add_argument("build_dispatch")


def _alive(ident: ProcessIdentity, budget: Budget) -> bool:
    try:
        return _stat(ident.pid, budget)[0] == ident
    except (FileNotFoundError, ProcessLookupError):
        return False


def gone(slot: JsonObject, budget: Budget) -> bool:
    members = [ProcessIdentity(*_numbers(v)) for v in _list(slot["members"])]
    root = ProcessIdentity(*_numbers(slot["root"]))
    return (
        root in members
        and not slot.get("uncertain", False)
        and not any(_alive(member, budget) for member in members)
    )


def _members_accounted(
    slot: JsonObject, cpu: dict[ProcessIdentity, CpuTicks], budget: Budget
) -> bool:
    for item in _list(slot["members"]):
        member = ProcessIdentity(*_numbers(item))
        if member not in cpu and _alive(member, budget):
            return False
    return True


def tick(slot: JsonObject, path: Path, budget: Budget) -> None:
    root = ProcessIdentity(*_numbers(slot["root"]))
    start = time.monotonic_ns()
    elapsed = start - int(str(slot.get("attempt", 0)))
    if "attempt" in slot and 0 <= elapsed < 60_000_000_000:
        return
    previous = _prior(slot, root)
    _ = slot.pop("sample", None)
    uptime = host_os.boottime_ns()
    wall = time.time_ns()
    slot.update(status="unknown", attempt=start)
    save(path, slot, budget)
    if not _alive(root, budget):
        if gone(slot, budget):
            slot["status"] = "exited"
            save(path, slot, budget)
        return
    files: dict[str, FileMetadata | None] = {}
    cpu_ok = files_ok = True
    try:
        cpu = _tree(root, budget)
    except (OSError, ValueError, IndexError):
        cpu = {root: _stat(root.pid, budget)[2]}
        cpu_ok = False
    try:
        files = _files(Path(str(slot["worktree"])), _probes(slot["probes"]), budget)
    except (OSError, ValueError):
        files_ok = False
    if not _alive(root, budget):
        return
    cpu_ok = cpu_ok and _members_accounted(slot, cpu, budget)
    if cpu_ok:
        slot["members"] = list(cpu)
    slot["uncertain"] = not cpu_ok
    obs = Observation(
        root=root,
        boot_id=str(slot["boot"]),
        worktree=str(slot["worktree"]),
        tree="live",
        monotonic_ns=start,
        boottime_ns=uptime,
        wall_ns=wall,
        cpu=cpu,
        files=files,
        cpu_complete=cpu_ok,
        files_complete=files_ok,
    )
    result = evaluate(previous, obs, quiet_seconds=int(str(slot["quiet_seconds"])))
    if result.status == "active":
        slot["last_progress_ns"] = obs.wall_ns
    slot.update(
        status=result.status,
        sample=JsonObject(
            mono=start,
            uptime=obs.boottime_ns,
            wall=obs.wall_ns,
            cpu=[(*identity, *ticks) for identity, ticks in cpu.items()],
            files=files,
            cpu_ok=cpu_ok,
            files_ok=files_ok,
            since=result.quiet_since_ns,
            cpu_covered=result.cpu_covered,
            files_covered=result.files_covered,
            cpu_advance=result.cpu_advance,
            files_changed=result.files_changed,
        ),
    )
    if (
        result.crossed_threshold
        and result.quiet_since_ns is not None
        and "notice" not in slot
    ):
        slot["notice"] = JsonObject(
            key=f"stall:{slot['dispatch']}",
            state="pending",
            dispatch=slot["dispatch"],
            quiet_ns=start - result.quiet_since_ns,
            last_progress_ns=slot.get("last_progress_ns"),
            cpu_covered=result.cpu_covered,
            files_covered=result.files_covered,
        )
    save(path, slot, budget)

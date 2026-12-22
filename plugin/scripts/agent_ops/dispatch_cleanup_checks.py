"""The carve-out checks behind ``agent-ops dispatch-cleanup``, each refusing by exception."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import (
    clean_receipt,
    cleanup_live,
    dispatch_launch,
    dispatch_stale,
    host_clean_panes,
    interactive_store,
)
from agent_ops.jsontypes import JsonObject, loads_object

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

    from agent_ops.commands import Runner
    from agent_ops.dispatch_worktree_store import DispatchWorktree


PROC = Path("/proc")


class Refused(Exception):
    """One carve-out check failed; nothing was changed."""

    def __init__(self, code: str, reason: str) -> None:
        super().__init__(reason)
        self.code: str = code


@dataclass(frozen=True)
class Tools:
    """The git and Herdr runners plus the live-process cwd scan."""

    git: Runner
    herdr: Runner
    process_cwds: Callable[[], Iterable[tuple[int, Path]]]


def proc_cwds() -> list[tuple[int, Path]]:
    """The PID and cwd of every process this user can read under ``/proc``."""
    if not PROC.is_dir():
        # An empty list would read as "no process is in the worktree".
        raise Refused("live-cwd", f"cannot list process cwds without {PROC}")
    found: list[tuple[int, Path]] = []
    for entry in PROC.glob("[0-9]*"):
        try:
            found.append((int(entry.name), (entry / "cwd").readlink()))
        except (OSError, ValueError):
            continue
    return found


def _shell_pid(herdr: Runner, pane: str) -> int:
    """The idle pane's own shell PID; refuse if the pane runs any child command."""
    if clean_receipt.pane_has_live_children(herdr, pane, require_evidence=True):
        raise Refused("pane-busy", f"pane {pane} in the worktree runs a command")
    res = herdr(["pane", "process-info", "--pane", pane])
    parsed = loads_object(res.stdout) if res.returncode == 0 else None
    result = parsed.get("result") if parsed is not None else None
    info = result.get("process_info") if isinstance(result, JsonObject) else None
    pid = info.get("shell_pid") if isinstance(info, JsonObject) else None
    if not isinstance(pid, int) or isinstance(pid, bool):
        raise Refused("herdr", f"herdr gave no shell PID for pane {pane}")
    return pid


def machine(state: Path, ident: str) -> str:
    path = state / "dispatches" / f"{ident}.json"
    try:
        row = loads_object(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return "local"
    except (OSError, UnicodeError) as exc:
        raise Refused("store", f"cannot read {path}: {exc}") from exc
    raw = row.get("machine") if row is not None else None
    return raw.strip() if isinstance(raw, str) and raw.strip() else "local"


def _check_agent(rec: DispatchWorktree, herdr: Runner) -> None:
    """Check 4: the dispatch agent is absent from live Herdr agents."""
    live = dispatch_launch.live_agents("local", herdr, {})
    if live is None or not rec.agent or rec.agent in live:
        raise Refused("live-agent", f"agent {rec.agent or '?'} is live or unverifiable")


def _pane_id(row: JsonObject) -> str:
    return str(row.get("pane_id") or "")


def _inside(rows: list[JsonObject], wt: Path) -> list[JsonObject]:
    return [
        r for r in rows if Path(str(r.get("cwd") or "/")).resolve().is_relative_to(wt)
    ]


def check_live(rec: DispatchWorktree, tools: Tools) -> list[str]:
    """Checks 4-6; return the agentless pane IDs inside the worktree."""
    _check_agent(rec, tools.herdr)
    wt = Path(rec.worktree).resolve()
    panes = interactive_store.herdr_rows(tools.herdr, ["pane", "list"], "panes")
    if panes is None:
        raise Refused("herdr", "herdr pane list failed")
    inside = _inside(panes, wt)
    if busy := [_pane_id(r) for r in inside if not host_clean_panes.agentless(r)]:
        raise Refused("pane-agent", f"pane {busy[0]} in the worktree has an agent")
    idle = sorted({_pane_id(r) for r in inside} - {""})
    shells = {_shell_pid(tools.herdr, pane) for pane in idle}
    others = [r for r in panes if _pane_id(r) not in idle]
    snap = cleanup_live.live_herdr_from_rows(others, [], frozenset())
    procs = [c for pid, c in tools.process_cwds() if pid not in shells]
    if any(c.is_relative_to(wt) for c in [*(snap.cwds if snap else ()), *procs]):
        raise Refused("live-cwd", f"a live process or pane has its cwd in {wt}")
    return idle


def check_worktree(rec: DispatchWorktree, git: Runner) -> str:
    """Check 3: clean, and HEAD still at the recorded base commit."""
    head = dispatch_stale.clean_head(Path(rec.worktree), git)
    if not head:
        raise Refused("dirty", f"worktree {rec.worktree} is dirty or unreadable")
    if head != rec.base_commit:
        raise Refused(
            "own-commits",
            f"HEAD {head[:12]} is not base {rec.base_commit[:12]}; the carve-out covers "
            "only untouched worktrees",
        )
    return head

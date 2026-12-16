"""Skeleton-stall guardrail for ``agent-ops tick``."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from agent_ops import handoffs, herdr_launch, ledger, units, wake
from agent_ops.commands import make_runner
from agent_ops.jsontypes import JsonObject, loads_object

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from agent_ops.commands import Runner

_RESTING = frozenset({"idle", "done"})
_OVERSEE = "oversee"


class _RunLike(Protocol):
    @property
    def id(self) -> str: ...
    @property
    def units_repo(self) -> str | None: ...


class _TickWake(Protocol):
    @property
    def repo(self) -> Path: ...
    @property
    def run(self) -> _RunLike: ...
    @property
    def folder(self) -> Path: ...
    @property
    def now(self) -> float: ...
    @property
    def active_writable(self) -> int: ...
    @property
    def spawned(self) -> Sequence[str]: ...
    @property
    def wake(self) -> bool: ...
    @property
    def dry_run(self) -> bool: ...
    @property
    def herdr(self) -> Runner | None: ...


@dataclass(frozen=True)
class UnitSnapshot:
    """Plan, effective unit statuses, and merged unit IDs for one tick pass."""

    state: units.PlanState
    effective: units.Units
    merged: frozenset[str]


def _needs_consult(repo: Path, run_id: str, row: units.Unit, plan_sha: str) -> bool:
    return units.needs_consult(repo, run_id, row, plan_sha) and not (
        units.consult_satisfied(repo, run_id, row.id, plan_sha)
    )


def blocked_and_held(
    repo: Path, run_id: str, snap: UnitSnapshot
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Return ``(blocked_skeletons, held_todo)`` for a skeleton-blocked run."""
    if snap.state.approval is None:
        return (), ()
    finished = units.satisfied_deps(snap.effective, snap.merged, snap.state.done)
    blocked = tuple(
        u.id
        for u in snap.effective.units
        if u.skeleton and u.status == "blocked" and u.id not in finished
    )
    if not blocked:
        return (), ()
    sha = snap.state.approval.plan_sha
    held = tuple(
        u.id
        for u in snap.effective.units
        if u.status == "todo"
        and u.id not in snap.merged
        and not u.skeleton
        and set(u.depends_on) <= finished
        and not _needs_consult(repo, run_id, u, sha)
    )
    return blocked, held


def _leader_resting(herdr: Runner, target: str) -> bool:
    res = herdr(["agent", "get", target])
    raw = loads_object(res.stdout) if res.returncode == 0 else None
    result = raw.get("result") if raw is not None else None
    agent = result.get("agent") if isinstance(result, JsonObject) else None
    status = agent.get("agent_status") if isinstance(agent, JsonObject) else None
    return isinstance(status, str) and status.lower() in _RESTING


def _notice_status(recipient: str, msg: str, key: str) -> str:
    item = handoffs.find_handoff(wake.receipt_id(recipient, msg, key))
    if item is None:
        return "missing"
    return "unacked" if item.delivered is None and item.done is None else "acked"


def _block_episodes(folder: Path, blocked: tuple[str, ...]) -> str:
    counts: dict[str, int] = dict.fromkeys(blocked, 0)
    last: dict[str, float] = dict.fromkeys(blocked, 0.0)
    for entry in ledger.read(folder):
        uid = entry.fields.get("unit")
        if (
            entry.kind in (ledger.BLOCKED, "consult-block")
            and isinstance(uid, str)
            and uid in counts
        ):
            counts[uid] += 1
            last[uid] = entry.time
    return ",".join(f"{u}:{counts[u]}:{last[u]}" for u in blocked)


def _stall_message(
    req: _TickWake, title: str, blocked: tuple[str, ...], held: tuple[str, ...]
) -> tuple[str, str]:
    b_txt, h_txt = ", ".join(blocked), ", ".join(held)
    episodes = _block_episodes(req.folder, blocked)
    fp = hashlib.sha256(f"{b_txt}|{h_txt}|{episodes}".encode()).hexdigest()[:16]
    key = f"tick:{req.run.id}:skeleton-stall:{fp}"
    msg = (
        f"skeleton-stall: blocked {b_txt}; held {h_txt}\n"
        f'Run "{title}" ({req.run.id}): '
        f"blocked skeleton {b_txt} holds todo {h_txt}."
    )
    return key, msg


def _deliver_stall(
    req: _TickWake,
    blocked: tuple[str, ...],
    held: tuple[str, ...],
    title: str,
    log_event: Callable[..., None],
) -> bool:
    target, div = (
        herdr_launch.leader_for_repo(Path(req.run.units_repo))
        if req.run.units_repo
        else (_OVERSEE, None)
    )
    recipient = wake.queue_for(target, div)
    key, msg = _stall_message(req, title, blocked, held)
    status = _notice_status(recipient, msg, key)
    herdr = req.herdr or make_runner("herdr")
    skip = status == "acked" or (
        status == "unacked" and not _leader_resting(herdr, target)
    )
    if skip:
        return False
    opts = wake.WakeOptions(key=key, now=req.now, pointer=True, realert=True)
    res = wake.wake_agent(target, msg, division=div, opts=opts)
    if res.outcome != "queued":
        if res.detail:
            log_event(
                "tick-wake-failed", run=req.run.id, agent=target, error=res.detail
            )
        return False
    if recipient == _OVERSEE:
        _ = wake.mark_oversee_owed(queued=True, wake=True)
    flushed = wake.flush_pointer(recipient, herdr)
    if status == "unacked" and not flushed:
        return False
    log_event(
        "skeleton-stall",
        run=req.run.id,
        blocked_skeleton=list(blocked),
        held_units=list(held),
    )
    return True


def handle_tick(
    req: _TickWake,
    snap: UnitSnapshot,
    title: str,
    log_event: Callable[..., None],
) -> bool | None:
    """Handle a skeleton stall for one tick; ``None`` when not stalled."""
    if req.active_writable != 0 or req.spawned:
        return None
    blocked, held = blocked_and_held(req.repo, req.run.id, snap)
    if not (blocked and held):
        return None
    if not req.wake or req.dry_run:
        return False
    return _deliver_stall(req, blocked, held, title, log_event)

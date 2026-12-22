"""Dispatch queue drain."""

from __future__ import annotations

import os
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass
from threading import Event
from typing import TYPE_CHECKING

from agent_ops import (
    dispatch_gate,
    dispatch_queue_claims,
    review_backpressure,
)
from agent_ops import dispatch_queue_store as store

if TYPE_CHECKING:
    from collections.abc import Callable
    from concurrent.futures import Future

    from agent_ops.dispatch_worker import DispatchOptions, DispatchResult, herdr_launch

    PermFn = Callable[[str, int, str | None], herdr_launch.PermSpec]
    Launch = Callable[[DispatchOptions, store.QueuedDispatch], DispatchResult]

from agent_ops.dispatch_queue_launch import launch_one as _launch_one


@dataclass
class _DrainState:
    results: dict[str, str]
    running: dict[str, tuple[store.QueuedDispatch, Future[str]]]
    pending: list[store.QueuedDispatch]
    deferred: set[str]
    claims: dict[str, dispatch_queue_claims.Claim]


def gated(opts: DispatchOptions, entry: store.QueuedDispatch) -> DispatchResult:
    """Launch through admission with the dispatching shell's kept settings."""
    environ = {**os.environ, **entry.env}
    return dispatch_gate.dispatch(opts, environ=environ, queued=entry.id)


def _ordered_launch(
    entry: store.QueuedDispatch,
    perm_fn: PermFn,
    moment: float,
    ready: Event,
    slots: dispatch_gate.ReviewSlots,
) -> str:
    def launch(opts: DispatchOptions, row: store.QueuedDispatch) -> DispatchResult:
        return dispatch_gate.dispatch(
            opts,
            environ={**os.environ, **row.env},
            queued=row.id,
            reserved=ready.set,
            slots=slots,
        )

    try:
        return _launch_one(entry, perm_fn, launch, moment)
    finally:
        ready.set()


def _schedule(
    pool: ThreadPoolExecutor,
    state: _DrainState,
    perm_fn: PermFn,
    moment: float,
    candidate: tuple[int, int],
) -> None:
    index, starting = candidate
    entry = state.pending.pop(index)
    future = _start_claimed(
        pool, entry, perm_fn=perm_fn, moment=moment, starting=starting
    )
    if future is None:
        state.deferred.add(entry.id)
        state.pending.insert(index, entry)
    else:
        state.running[entry.id] = (entry, future)


def drain_rows(
    queue: tuple[store.QueuedDispatch, ...],
    perm_fn: PermFn,
    moment: float,
    launch: Launch | None,
) -> dict[str, list[str]]:
    """Reserve RAM in eligible FIFO order. Revisit conflicts as launches finish."""
    cfg = review_backpressure.load_config()
    claims = dispatch_queue_claims.batch(queue) if not launch and len(queue) > 1 else {}
    state = _DrainState({}, {}, list(queue), set(), claims)
    with ThreadPoolExecutor(max_workers=4) as pool:
        while state.pending or state.running:
            _collect_finished(state)
            candidate = _eligible(state, cfg)
            if candidate is None:
                _await_running(state)
                continue
            if not state.claims:
                entry = state.pending.pop(candidate[0])
                if _backpressure_holds(entry, launch, cfg, moment):
                    continue
                state.results[entry.id] = _launch_one(
                    entry, perm_fn, launch or gated, moment
                )
                continue
            _schedule(pool, state, perm_fn, moment, candidate)
    return {
        outcome: [entry.id for entry in queue if state.results.get(entry.id) == outcome]
        for outcome in ("started", "failed")
    }


def _await_running(state: _DrainState) -> None:
    if state.running:
        _ = wait(
            [future for _, future in state.running.values()],
            return_when=FIRST_COMPLETED,
        )


def _collect_finished(state: _DrainState) -> None:
    for key, (_, future) in tuple(state.running.items()):
        if future.done():
            state.results[key] = future.result()
            del state.running[key]


def _eligible(
    state: _DrainState, cfg: review_backpressure.BackpressureConfig
) -> tuple[int, int] | None:
    if not state.pending or len(state.running) >= 4:
        return None
    if not state.claims:
        return (0, 0)
    earlier = dispatch_queue_claims.Claims(state.claims[key] for key in state.running)
    for index, entry in enumerate(state.pending):
        builds = _running_builds(entry, state.running)
        limited = builds and (
            entry.id in state.deferred or 0 < cfg.limit_for(entry.division) <= builds
        )
        if not limited and not earlier.blocks(state.claims[entry.id]):
            return index, builds
        earlier.add(state.claims[entry.id])
    return None


def _running_builds(
    entry: store.QueuedDispatch,
    running: dict[str, tuple[store.QueuedDispatch, Future[str]]],
) -> int:
    if entry.mode != "build":
        return 0
    return sum(
        row.mode == "build" and row.division == entry.division
        for row, _ in running.values()
    )


def _backpressure_holds(
    entry: store.QueuedDispatch,
    launch: Launch | None,
    cfg: review_backpressure.BackpressureConfig,
    moment: float,
) -> bool:
    if not launch or entry.mode != "build" or cfg.limit_for(entry.division) <= 0:
        return False
    verdict = review_backpressure.check_backpressure(entry.division, config=cfg)
    if verdict.admitted:
        return False
    store.mark(entry.id, last_reason=verdict.reason(), last_attempt_at=moment)
    return True


def _start_claimed(
    pool: ThreadPoolExecutor,
    entry: store.QueuedDispatch,
    *,
    perm_fn: PermFn,
    moment: float,
    starting: int,
) -> Future[str] | None:
    ready = Event()
    slots = dispatch_gate.ReviewSlots(starting)
    future = pool.submit(_ordered_launch, entry, perm_fn, moment, ready, slots)
    _ = ready.wait()
    if slots.deferred:
        _ = future.result()
        return None
    return future

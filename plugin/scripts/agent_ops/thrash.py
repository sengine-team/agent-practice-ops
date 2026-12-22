"""Thrash circuit breaker for ``agent-ops tick``.

A run thrashes when it keeps starting sessions but merges nothing, or when
the same ``need`` or hook denial repeats. Detection reads only the run
ledger. On a trip the breaker records ``thrash-trip``, files one blocker
brief, wakes the lead and pauses the run. Each step is idempotent, so a
crash between steps is finished by the next tick.
"""

from __future__ import annotations

import hashlib
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import briefs, herdr_launch, ledger, preempt, run_policy, skeleton_stall
from agent_ops.brief_records import BriefInput

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

TRIP = "thrash-trip"
RESUME = "thrash-resume"
DENY = "hook-deny"
_SPAWNS = frozenset({"spawn", "spawn-resumed"})
_DIRS = re.compile(r"/(?:[^\s/]+/)+")
_HEX = re.compile(r"\b[0-9a-f]{7,}\b")
_INT = re.compile(r"\d+")
_SPACE = re.compile(r"\s+")


@dataclass(frozen=True)
class Trip:
    """One tripped rule: what repeated, how often, and since when."""

    rule: str
    window_start: float
    sessions: int
    count: int
    unit: str = ""
    text: str = ""
    signature: str = ""

    @property
    def fingerprint(self) -> str:
        return hashlib.sha256(f"{self.rule}|{self.window_start}".encode()).hexdigest()[
            :16
        ]


def normalize_need(text: str) -> str:
    """Fold SHAs, numbers, directories and spacing so repeats compare equal."""
    low = _DIRS.sub("<dir>/", text.lower())
    low = _INT.sub("<n>", _HEX.sub("<sha>", low))
    return _SPACE.sub(" ", low).strip()


def _window(entries: Sequence[ledger.Entry]) -> tuple[int, float]:
    """Index and time where the window starts: after the last merge or resume."""
    for idx in range(len(entries) - 1, -1, -1):
        if entries[idx].kind in (ledger.MERGED, RESUME):
            return idx + 1, entries[idx].time
    return 0, 0.0


def _text(entry: ledger.Entry, key: str) -> str:
    val = entry.fields.get(key)
    return val if isinstance(val, str) else ""


def _repeat_need(window: Sequence[ledger.Entry], limit: int, base: Trip) -> Trip | None:
    counts: Counter[tuple[str, str]] = Counter(
        (_text(e, "unit"), normalize_need(_text(e, "text")))
        for e in window
        if e.kind == "need"
    )
    for (unit, text), n in counts.most_common(1):
        if limit and n >= limit:
            return Trip("repeat-need", base.window_start, base.sessions, n, unit, text)
    return None


def _repeat_deny(window: Sequence[ledger.Entry], limit: int, base: Trip) -> Trip | None:
    seen: defaultdict[tuple[str, str], set[str]] = defaultdict(set)
    for e in window:
        if e.kind == DENY:
            seen[_text(e, "unit"), _text(e, "signature")].add(_text(e, "session"))
    for (unit, sig), who in seen.items():
        if limit and len(who) >= limit:
            return Trip(
                "repeat-deny",
                base.window_start,
                base.sessions,
                len(who),
                unit,
                signature=sig,
            )
    return None


def detect(
    entries: Sequence[ledger.Entry], policy: run_policy.RunPolicy | None
) -> Trip | None:
    """The first rule the ledger trips inside its window, or None."""
    limit, repeats, denied = (policy or run_policy.RunPolicy()).thrash
    if limit == 0:
        return None
    start, since = _window(entries)
    window = entries[start:]
    sessions = sum(1 for e in window if e.kind in _SPAWNS)
    base = Trip("session-churn", since, sessions, sessions)
    if sessions >= limit:
        return base
    return _repeat_need(window, repeats, base) or _repeat_deny(window, denied, base)


def _detail(trip: Trip) -> str:
    if trip.rule == "repeat-need":
        return f"unit {trip.unit} logged the same need {trip.count} times: {trip.text}"
    if trip.rule == "repeat-deny":
        return (
            f"unit {trip.unit}: {trip.count} sessions hit the same hook denial "
            f"(signature {trip.signature})"
        )
    return f"{trip.sessions} sessions started with no merge"


def _record(
    folder: Path, entries: Sequence[ledger.Entry], trip: Trip, now: float
) -> None:
    start, _ = _window(entries)
    if any(e.kind == TRIP for e in entries[start:]):
        return
    ledger.append(
        folder,
        TRIP,
        now,
        rule=trip.rule,
        window_start=trip.window_start,
        sessions=trip.sessions,
        merged=0,
        count=trip.count,
        unit=trip.unit,
        text=trip.text,
        signature=trip.signature,
    )


def handle_tick(
    req: skeleton_stall.TickWake,
    policy: run_policy.RunPolicy | None,
    title: str,
    log_event: Callable[..., None],
) -> Trip | None:
    """Trip the breaker for one ``running`` run; None when it does not thrash."""
    entries = ledger.read(req.folder)
    trip = detect(entries, policy)
    if trip is None or req.dry_run:
        return trip
    _record(req.folder, entries, trip, req.now)
    run_id = req.run.id
    detail = _detail(trip)
    summary = (
        f"Run {run_id} thrashed ({trip.rule}): {detail}. The run is paused. "
        f"Fix the cause, then resume it with `agent-ops resume {run_id}`."
    )
    repo = req.run.units_repo or ""
    _, division = herdr_launch.leader_for_repo(Path(repo)) if repo else ("", None)
    if division:
        _ = briefs.add_brief(
            BriefInput(
                division,
                f"thrash: {title} paused ({trip.rule})",
                summary,
                severity="blocker",
                repo=repo,
                run_id=run_id,
            ),
            now=req.now,
            reuse_open=True,
        )
    if req.wake:
        key = f"tick:{run_id}:thrash:{trip.fingerprint}"
        msg = f"thrash: {trip.rule}\n{summary}"
        fields = {"rule": trip.rule, "sessions": trip.sessions}
        notice = skeleton_stall.LeadWake(key, msg, "thrash-wake", fields)
        _ = skeleton_stall.deliver_lead_wake(req, notice, log_event)
    if preempt.pause_run(run_id, f"thrash: {trip.rule} {detail}", req.now):
        log_event("thrash-pause", run=run_id, rule=trip.rule)
    return trip

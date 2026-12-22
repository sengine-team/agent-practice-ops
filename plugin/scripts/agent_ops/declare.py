"""Run records and the short declaration format, such as ``8h``."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from agent_ops import paths

EXAMPLE = 'agent-ops start 8h "fix the cache"'
DEFAULT_STUCK_MINUTES = 45
DEFAULT_AGENTS_PER_ITEM = 20
DEFAULT_GATE_RUNS_PER_HOUR = 60
MIN_AGENTS = 60
DEFAULT_DRAIN_GRACE_S = 600.0
OVERNIGHT_HOUR = 7

_AMOUNT = r"\d+(?:\.\d+)?"
_DURATION = re.compile(rf"(?:({_AMOUNT})h)?(?:({_AMOUNT})m)?", re.IGNORECASE)
_CLOCK = re.compile(r"(\d{1,2})(?::(\d{2}))?\s*(am|pm)?", re.IGNORECASE)
_INT_KEYS = {
    "agents": "max_agents",
    "max_agents": "max_agents",
    "per_item": "agents_per_item",
    "agents_per_item": "agents_per_item",
}
_MINUTE_KEYS = {"stuck": "stuck_minutes", "stuck_minutes": "stuck_minutes"}
_MERIDIEM = frozenset({"am", "pm"})


def _default_notify() -> list[str]:
    return ["notify-send", "agent-ops"]


@dataclass
class Run:
    """One declared or adopted run of agent work."""

    id: str
    goal: str
    hours: float
    deadline: float
    created: float
    max_agents: int
    title: str = ""
    stuck_minutes: int = DEFAULT_STUCK_MINUTES
    agents_per_item: int = DEFAULT_AGENTS_PER_ITEM
    gate_runs_per_hour: int = DEFAULT_GATE_RUNS_PER_HOUR
    progress: list[str] = field(default_factory=list[str])
    notify: list[str] = field(default_factory=_default_notify)
    report: str = ""
    status: str = "running"
    sessions: list[str] = field(default_factory=list[str])
    source: str = "declared"
    repos: list[str] = field(default_factory=list[str])
    units_repo: str | None = None
    integrator_session: str | None = None
    mode_sessions: dict[str, str] = field(default_factory=dict[str, str])
    # Counters for the whole run, summed over its sessions. Progress never resets them.
    agents: int = 0
    gate_times: dict[str, list[float]] = field(default_factory=dict[str, list[float]])
    wrap_started: float | None = None
    # The adopted marker, such as ``codex:<thread>:<started ms>``; empty when declared.
    marker: str = ""
    # Set by `agent-ops drain`: when it began, and how long workers get.
    draining_since: float | None = None
    drain_grace_s: float = DEFAULT_DRAIN_GRACE_S
    worker_kind: str | None = None
    worker_model: str | None = None
    # Per-launch Codex ``-c KEY=VALUE`` overrides for this run's codex sessions.
    codex_config: list[str] = field(default_factory=list[str])


def _bad(problem: str) -> ValueError:
    return ValueError(f"{problem}. Example: {EXAMPLE}")


def _duration_hours(token: str) -> float | None:
    match = _DURATION.fullmatch(token)
    if not token or match is None:
        return None
    return float(match.group(1) or 0) + float(match.group(2) or 0) / 60


def _clock_deadline(token: str, now: float) -> float:
    match = _CLOCK.fullmatch(token)
    if match is None:
        raise _bad(f"Cannot read the time {token!r}")
    hour = int(match.group(1))
    minute = int(match.group(2) or 0)
    suffix = (match.group(3) or "").lower()
    if suffix:
        if not 1 <= hour <= 12:
            raise _bad(f"Cannot read the time {token!r}")
        hour = hour % 12 + (12 if suffix == "pm" else 0)
    if hour > 23 or minute > 59:
        raise _bad(f"Cannot read the time {token!r}")
    return _next_local(now, hour, minute)


def _next_local(now: float, hour: int, minute: int) -> float:
    start = datetime.fromtimestamp(now)
    target = start.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if target.timestamp() <= now:
        target += timedelta(days=1)
    return target.timestamp()


def _run_id(now: float) -> str:
    import secrets

    stamp = datetime.fromtimestamp(now).strftime("%Y%m%d-%H%M")
    return f"r-{stamp}-{secrets.token_hex(2)}"


def _positive_int(key: str, value: str) -> int:
    if not value.isdecimal() or int(value) < 1:
        raise _bad(f"{key} needs a positive whole number, got {value!r}")
    return int(value)


def _add_override(overrides: dict[str, int], key: str, value: str) -> None:
    """Record one ``key=value`` word in ``overrides``, or refuse it."""
    if key in _INT_KEYS:
        overrides[_INT_KEYS[key]] = _positive_int(key, value)
    elif key in _MINUTE_KEYS:
        if value.isdecimal():
            minutes = _positive_int(key, value)
        else:
            length = _duration_hours(value)
            if length is None or length <= 0:
                raise _bad(f"{key} needs a length like 60m, 1h or 4h30m, got {value!r}")
            minutes = round(length * 60)
        overrides[_MINUTE_KEYS[key]] = minutes
    else:
        raise _bad(f"Unknown option {key!r}")


def parse_short(text: str, now: float) -> Run:
    """Parse ``8h``, ``90m``, ``4h30m``, ``till 6am``, ``till 6 pm``, ``until 06:00`` or
    ``overnight``.

    Text after the time is the goal. ``key=value`` words are overrides.
    """
    tokens = text.split()
    if not tokens:
        raise _bad("Give a length of time")
    head = tokens[0].lower()
    rest = tokens[1:]
    if head in ("till", "until"):
        if not rest:
            raise _bad(f"{head} needs a time")
        clock, rest = rest[0], rest[1:]
        if rest and rest[0].lower() in _MERIDIEM:
            clock, rest = clock + rest[0], rest[1:]
        deadline = _clock_deadline(clock, now)
        hours = (deadline - now) / 3600
    elif head == "overnight":
        deadline = _next_local(now, OVERNIGHT_HOUR, 0)
        hours = (deadline - now) / 3600
    else:
        parsed = _duration_hours(head)
        if parsed is None or parsed <= 0:
            raise _bad(f"Cannot read the length {tokens[0]!r}")
        hours = parsed
        deadline = now + hours * 3600
    goal_words: list[str] = []
    overrides: dict[str, int] = {}
    for word in rest:
        key, sep, value = word.partition("=")
        if not sep:
            goal_words.append(word)
        else:
            _add_override(overrides, key, value)
    return make_run(
        goal=" ".join(goal_words),
        hours=hours,
        deadline=deadline,
        now=now,
        max_agents=overrides.get("max_agents"),
        stuck_minutes=overrides.get("stuck_minutes", DEFAULT_STUCK_MINUTES),
        agents_per_item=overrides.get("agents_per_item", DEFAULT_AGENTS_PER_ITEM),
    )


def make_run(
    *,
    goal: str,
    hours: float,
    deadline: float,
    now: float,
    source: str = "declared",
    max_agents: int | None = None,
    stuck_minutes: int = DEFAULT_STUCK_MINUTES,
    agents_per_item: int = DEFAULT_AGENTS_PER_ITEM,
) -> Run:
    """Build a run with the shared defaults. Adoption uses this too."""
    run_id = _run_id(now)
    return Run(
        id=run_id,
        goal=goal,
        hours=hours,
        deadline=deadline,
        created=now,
        max_agents=max_agents or max(MIN_AGENTS, round(60 * hours)),
        stuck_minutes=stuck_minutes,
        agents_per_item=agents_per_item,
        report=str(paths.run_dir(run_id) / "report.md"),
        source=source,
    )


def _hours_label(hours: float) -> str:
    if hours < 1:
        return f"{round(hours * 60)}m"
    if abs(hours - round(hours)) < 0.05:
        return f"{round(hours)}h"
    return f"{hours:.1f}h"


def describe(run: Run) -> str:
    """One line saying what the run is allowed to do, title ahead of ID."""
    until = datetime.fromtimestamp(run.deadline).strftime("%H:%M")
    goal = " ".join(run.goal.split())
    title = (
        " ".join(run.title.split()).replace('"', "'")
        or goal.replace('"', "'")
        or "Untitled run"
    )
    detail = f' "{goal}"' if goal and goal.lower() != title.lower() else ""
    return (
        f'Run "{title}" ({run.id}):{detail} until {until} ({_hours_label(run.hours)}), '
        f"up to {run.max_agents} agents, "
        f"pauses after {run.stuck_minutes} min without progress."
    )

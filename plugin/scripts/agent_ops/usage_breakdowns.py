"""Aggregate normalized usage and transcript activity for an already scoped window."""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING, Literal, Protocol

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

Role = Literal[
    "orchestration",
    "build",
    "review",
    "investigate",
    "garden",
    "release",
    "interactive",
    "unknown",
]
_HOSTS = ("agy", "claude", "codex", "grok")
_LARGE_CONTEXT = 100_000


_ROLES: dict[str, Role] = {
    "oversee": "orchestration",
    "route": "orchestration",
    "orchestration": "orchestration",
    "build": "build",
    "review": "review",
    "investigate": "investigate",
    "research": "investigate",
    "garden": "garden",
    "release": "release",
    "interactive": "interactive",
}


def classify_role(
    *, mode: str = "", standing_role: str = "", session_id: str = ""
) -> Role:
    """Use recorded session metadata, independent of the session's model."""
    standing = standing_role.strip().lower()
    if standing in {"oversee", "route", "orchestration", "ovr"}:
        return "orchestration"
    if any(
        value.strip().lower().endswith(":ovr") for value in (standing, mode, session_id)
    ):
        return "orchestration"
    return _ROLES.get(mode.strip().lower(), "unknown")


@dataclass(frozen=True)
class UsageTotals:
    input_tokens: int = 0
    output_tokens: int = 0
    model_calls: int = 0

    def __add__(self, other: UsageTotals) -> UsageTotals:
        return UsageTotals(
            self.input_tokens + other.input_tokens,
            self.output_tokens + other.output_tokens,
            self.model_calls + other.model_calls,
        )

    def remainder(self, other: UsageTotals) -> UsageTotals | None:
        remaining = UsageTotals(
            self.input_tokens - other.input_tokens,
            self.output_tokens - other.output_tokens,
            self.model_calls - other.model_calls,
        )
        if (
            min(remaining.input_tokens, remaining.output_tokens, remaining.model_calls)
            < 0
        ):
            return None
        return remaining


@dataclass(frozen=True)
class ModelUsage:
    """Measured allocation for a raw model ID. Unreported call counts stay unallocated."""

    model: str
    totals: UsageTotals


@dataclass(frozen=True, kw_only=True)
class ContextObservation:
    """A normalized usage observation joined to its logical prompt or provider turn."""

    turn_id: str
    input_tokens: int | None
    model_calls: int = 1
    prompt_overhead_tokens: int | None = None


class NamedTool(Protocol):
    @property
    def name(self) -> str: ...
    @property
    def skill(self) -> str: ...


class SkillPrompt(Protocol):
    @property
    def skills(self) -> tuple[str, ...]: ...


class NamedActivity(Protocol):
    @property
    def tools(self) -> Sequence[NamedTool]: ...
    @property
    def prompts(self) -> Sequence[SkillPrompt]: ...


@dataclass(frozen=True, kw_only=True)
class SessionUsage:
    host: str
    session_key: str
    totals: UsageTotals
    role: Role = "unknown"
    models: tuple[ModelUsage, ...] = ()
    activity: NamedActivity | None = None
    context: tuple[ContextObservation, ...] = ()


def _reconciled(session: SessionUsage) -> Iterable[ModelUsage]:
    assigned = sum((item.totals for item in session.models), UsageTotals())
    remaining = session.totals.remainder(assigned)
    if remaining is None:
        yield ModelUsage("unknown", session.totals)
        return
    yield from session.models
    if not session.models or remaining != UsageTotals():
        yield ModelUsage("unknown", remaining)


def _usage_rows(
    grouped: dict[tuple[str, ...], UsageTotals], columns: tuple[str, ...]
) -> list[dict[str, object]]:
    return [
        {**dict(zip(columns, key, strict=True)), **asdict(totals)}
        for key, totals in sorted(grouped.items())
    ]


def group_usage(sessions: Iterable[SessionUsage]) -> dict[str, object]:
    """Return role and host/model rows, preserving the authoritative session totals."""
    roles: defaultdict[tuple[str, ...], UsageTotals] = defaultdict(UsageTotals)
    models: defaultdict[tuple[str, ...], UsageTotals] = defaultdict(UsageTotals)
    crossed: defaultdict[tuple[str, ...], UsageTotals] = defaultdict(UsageTotals)
    for session in sessions:
        roles[(session.role,)] += session.totals
        for item in _reconciled(session):
            model = item.model.strip() or "unknown"
            models[(session.host, model)] += item.totals
            crossed[(session.role, session.host, model)] += item.totals
    return {
        "by_role": _usage_rows(roles, ("role",)),
        "by_model": _usage_rows(models, ("host", "model")),
        "by_role_model": _usage_rows(crossed, ("role", "host", "model")),
    }


@dataclass
class ActivityCoverage:
    sessions: int = 0
    available_sessions: int = 0


def _count_rows(
    counts: Counter[tuple[str, str]], column: str
) -> list[dict[str, object]]:
    return [
        {"host": host, column: name, "count": count}
        for (host, name), count in sorted(
            counts.items(), key=lambda item: (-item[1], item[0])
        )
    ]


def group_activity(sessions: Iterable[SessionUsage]) -> dict[str, object]:
    """Count explicit invocations and call attempts from available activity streams."""
    skills: Counter[tuple[str, str]] = Counter()
    tools: Counter[tuple[str, str]] = Counter()
    coverage = {host: ActivityCoverage() for host in _HOSTS}
    for session in sessions:
        host = session.host
        counts = coverage.setdefault(host, ActivityCoverage())
        counts.sessions += 1
        activity = session.activity
        if activity is None:
            continue
        counts.available_sessions += 1
        for prompt in activity.prompts:
            skills.update((host, skill) for skill in prompt.skills)
        for tool in activity.tools:
            tools[(host, tool.name or "unknown")] += 1
            if tool.skill:
                skills[(host, tool.skill)] += 1
    return {
        "by_plugin": _count_rows(skills, "plugin_or_skill"),
        "by_tool": _count_rows(tools, "tool"),
        "activity_coverage": {
            host: asdict(counts) for host, counts in sorted(coverage.items())
        },
    }


@dataclass
class ContextCoverage:
    sessions: int = 0
    sessions_with_peaks: int = 0
    identified_turns: int = 0
    turns_with_peaks: int = 0
    unjoined_observations: int = 0
    turns_with_prompt_overhead: int = 0


def _percentiles(values: list[int]) -> dict[str, int | None]:
    if not values:
        return {"p50": None, "p90": None, "max": None}
    ordered = sorted(values)
    return {
        "p50": ordered[(len(ordered) + 1) // 2 - 1],
        "p90": ordered[(9 * len(ordered) + 9) // 10 - 1],
        "max": ordered[-1],
    }


def _record_peak(peaks: dict[str, int], turn: str, value: int | None) -> None:
    if value is not None and value >= 0:
        peaks[turn] = max(peaks.get(turn, value), value)


def _session_peaks(
    observations: Iterable[ContextObservation], coverage: ContextCoverage
) -> tuple[dict[str, int], dict[str, int]]:
    turns: set[str] = set()
    peaks: dict[str, int] = {}
    overhead: dict[str, int] = {}
    for observation in observations:
        turn = observation.turn_id
        if not turn:
            coverage.unjoined_observations += 1
            continue
        turns.add(turn)
        if observation.model_calls == 1:
            _record_peak(peaks, turn, observation.input_tokens)
            _record_peak(overhead, turn, observation.prompt_overhead_tokens)
    coverage.identified_turns += len(turns)
    coverage.turns_with_peaks += len(peaks)
    coverage.turns_with_prompt_overhead += len(overhead)
    coverage.sessions_with_peaks += bool(peaks)
    return peaks, overhead


def group_context(sessions: Iterable[SessionUsage]) -> dict[str, object]:
    """Summarize observed per-call peaks once per logical turn and rank large sessions."""
    coverage = {host: ContextCoverage() for host in _HOSTS}
    inputs: list[int] = []
    overheads: list[int] = []
    large: list[tuple[int, str, str, str]] = []
    for session in sessions:
        counts = coverage.setdefault(session.host, ContextCoverage())
        counts.sessions += 1
        peaks, overhead = _session_peaks(session.context, counts)
        inputs.extend(peaks.values())
        overheads.extend(overhead.values())
        if peaks:
            turn, peak = min(peaks.items(), key=lambda item: (-item[1], item[0]))
            if peak >= _LARGE_CONTEXT:
                large.append((-peak, session.host, session.session_key, turn))
    return {
        **_percentiles(inputs),
        "prompt_overhead": _percentiles(overheads),
        "top_sessions": [
            {
                "host": host,
                "session_key": key,
                "turn_id": turn,
                "peak_input_tokens": -peak,
            }
            for peak, host, key, turn in sorted(large)[:10]
        ],
        "coverage": {host: asdict(counts) for host, counts in sorted(coverage.items())},
    }

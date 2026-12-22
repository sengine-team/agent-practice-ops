"""Measure completed turns from explicit evidence; preserve unknown coverage."""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from typing import TYPE_CHECKING, NamedTuple

from agent_ops.garden_loop_health_io import num

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence

_PROGRESS = frozenset(
    {"dispatch", "merge", "hold-release", "state-change", "decision", "evidence"}
)


class Turn(NamedTuple):
    id: str
    subject: str
    role: str
    stamp: float
    outcome: str
    episode: str
    check: str


def decode_turn(row: Mapping[str, object]) -> Turn | None:
    """Read one completed interval with explicit outcome and replay identity."""
    ident, subject, role = (row.get(key) for key in ("id", "subject", "role"))
    outcome, episode, check = (
        row.get(key, "") for key in ("outcome", "episode", "check")
    )
    stamp = num(row.get("ended"))
    if (
        not isinstance(ident, str)
        or not ident
        or not isinstance(subject, str)
        or not subject
    ):
        return None
    if role not in ("desk", "worker") or stamp is None:
        return None
    if (
        not isinstance(outcome, str)
        or not isinstance(episode, str)
        or not isinstance(check, str)
    ):
        return None
    return Turn(ident, subject, role, stamp, outcome, episode, check)


@dataclass(frozen=True)
class TurnReport:
    lines: tuple[str, ...]
    candidates: tuple[str, ...]


def _episode(turn: Turn) -> tuple[str, str]:
    if turn.role == "desk" and turn.outcome == "no-op" and turn.episode:
        return turn.episode, ""
    if (
        turn.role == "worker"
        and turn.outcome == "check-failed"
        and turn.episode
        and turn.check
    ):
        return turn.episode, turn.check
    return "", ""


def _turn_counts(
    rows: Sequence[Turn],
) -> tuple[Counter[str], dict[tuple[str, str], list[str]], list[str]]:
    episodes: dict[tuple[str, str], list[str]] = defaultdict(list)
    counts: Counter[str] = Counter()
    desk_idle: list[str] = []
    for turn in sorted(rows, key=lambda row: (row.stamp, row.id)):
        if turn.role == "desk" and turn.outcome == "no-op":
            desk_idle.append(turn.id)
        if turn.outcome in _PROGRESS:
            episodes.clear()
            desk_idle.clear()
            counts["productive"] += 1
        elif (key := _episode(turn))[0]:
            prior = episodes[key]
            counts["thrash" if prior else "no-op"] += 1
            prior.append(turn.id)
        elif turn.outcome == "no-op":
            counts["no-op"] += 1
        else:
            counts["excluded"] += 1
    return counts, episodes, desk_idle


def _candidates(subject: str, rows: Sequence[Turn]) -> tuple[str, ...]:
    _, episodes, desk_idle = _turn_counts(rows)
    candidates = [
        f"{subject!r} {episode!r} {check!r} | turns {', '.join(ids[:3])}"
        for (episode, check), ids in sorted(episodes.items())
        if check and len(ids) >= 3
    ]
    if len(desk_idle) >= 3:
        candidates.append(f"{subject!r} | idle wakes {', '.join(desk_idle[:3])}")
    return tuple(candidates)


def _turn_line(subject: str, rows: Sequence[Turn], excluded: int) -> str:
    counts, _, _ = _turn_counts(rows)
    excluded += counts.pop("excluded", 0)
    eligible = counts.total()
    idle = counts["no-op"] + counts["thrash"]
    ratio = f"{idle / eligible:.1%}" if eligible else "unknown"
    return (
        f"{subject}: eligible={eligible}, productive={counts['productive']}, "
        f"no-op={counts['no-op']}, thrash={counts['thrash']}, excluded={excluded}, "
        f"no-op or thrash ratio={ratio}"
    )


def scan_turns(
    rows: Iterable[Turn], subjects: Iterable[str], window: tuple[float, float]
) -> TurnReport:
    """Group confirmed intervals and report coverage for inventoried subjects."""
    unique: dict[tuple[str, str], set[Turn]] = defaultdict(set)
    lo, hi = window
    for row in rows:
        if row.stamp <= hi:
            unique[row.subject, row.id].add(row)
    observed: dict[str, list[Turn]] = defaultdict(list)
    excluded: Counter[str] = Counter()
    for (subject, _), copies in unique.items():
        if len(copies) == 1:
            observed[subject].append(next(iter(copies)))
        elif any(row.stamp >= lo for row in copies):
            excluded[subject] += 1
    names = sorted(set(subjects) | observed.keys() | excluded.keys())
    return TurnReport(
        tuple(
            _turn_line(
                subject,
                [row for row in observed[subject] if row.stamp >= lo],
                excluded[subject],
            )
            for subject in names
        ),
        tuple(
            line
            for subject in names
            for line in _candidates(subject, observed[subject])
        ),
    )

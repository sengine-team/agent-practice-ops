"""Session-level determinism pattern evaluation over parsed activity."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_ops.garden_determinism_cmd import (
    NON_MUTATING_CLASSES,
    SAFE_SURVEY_CLASSES,
    SURVEY_MODES,
    SURVEY_PROMPT_RE,
    CmdClass,
    PatternKind,
    Role,
    classify_role,
    is_info_wake,
    mechanical_kind,
    turn_classes,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

    from agent_ops.garden_determinism_parse import SessionActivity, TurnActivity
    from agent_ops.garden_determinism_types import SessionLike

PATTERN_RECOMMENDATIONS: dict[PatternKind, str] = {
    "info-only-completion-wake": (
        "filter info-only completion wakes deterministically before waking LLM"
    ),
    "short-readonly-survey": (
        "replace 1-3 turn read-only survey dispatches with a deterministic CLI query"
    ),
    "mechanical-brief-turns": (
        "automate mechanical brief and handoff bookkeeping in deterministic hooks or CLI"
    ),
    "mechanical-branch-delete-turns": (
        "prune merged branches and worktrees deterministically in cleanup or tick"
    ),
    "mechanical-sprawl-grant-turns": (
        "automate recurring mechanical sprawl-grant checks in deterministic scripts or guards"
    ),
}

_MAX_SURVEY_TURNS = 3


@dataclass(frozen=True)
class DeterminismHit:
    """One flagged unnecessary-LLM pattern occurrence within a single session."""

    pattern: PatternKind
    role: Role
    division: str
    repo: str
    host: str
    session_key: str
    run_id: str
    turns: int
    occurrences: int
    transcript_path: str
    sample: str = ""

    def to_dict(self) -> dict[str, object]:
        return {
            "pattern": self.pattern,
            "role": self.role,
            "division": self.division,
            "repo": self.repo,
            "host": self.host,
            "session_key": self.session_key,
            "run_id": self.run_id,
            "turns": self.turns,
            "occurrences": self.occurrences,
            "transcript_path": self.transcript_path,
            "sample": self.sample,
        }


def _make_hit(
    rec: SessionLike,
    role: Role,
    pattern: PatternKind,
    occurrences: int,
    sample: str,
) -> DeterminismHit:
    return DeterminismHit(
        pattern=pattern,
        role=role,
        division=rec.division,
        repo=rec.repo,
        host=rec.host,
        session_key=rec.session_key,
        run_id=rec.run_id,
        turns=rec.effective_turns,
        occurrences=occurrences,
        transcript_path=rec.transcript_path,
        sample=sample[:120],
    )


def _is_short_readonly_survey(
    rec: SessionLike,
    role: Role,
    turns: Sequence[TurnActivity],
    all_info: Sequence[tuple[bool, set[CmdClass]]],
    *,
    truncated: bool = False,
) -> bool:
    if (
        truncated
        or role != "worker"
        or not (1 <= rec.effective_turns <= _MAX_SURVEY_TURNS)
    ):
        return False
    if not any(turn.tools for turn in turns):
        return False
    if any(
        has_write or not (cls <= SAFE_SURVEY_CLASSES) for has_write, cls in all_info
    ):
        return False
    if rec.mode.strip().lower() in SURVEY_MODES:
        return True
    first_prompt = next((t.prompt for t in turns if t.prompt), "")
    return bool(SURVEY_PROMPT_RE.search(first_prompt))


def _collect_wake_hits(
    rec: SessionLike,
    role: Role,
    turns: Sequence[TurnActivity],
    turn_info: Sequence[tuple[bool, set[CmdClass]]],
) -> list[DeterminismHit]:
    samples = [
        turn.prompt
        for turn, (has_write, classes) in zip(turns, turn_info, strict=True)
        if is_info_wake(turn, has_write, classes)
    ]
    if not samples:
        return []
    return [_make_hit(rec, role, "info-only-completion-wake", len(samples), samples[0])]


def _skip_worker_brief_tail(
    kind: PatternKind, role: Role, substantial: bool, count: int
) -> bool:
    return (
        kind == "mechanical-brief-turns"
        and role == "worker"
        and substantial
        and count < 2
    )


def _collect_mech_hits(
    rec: SessionLike,
    role: Role,
    recent_pairs: Sequence[tuple[TurnActivity, tuple[bool, set[CmdClass]]]],
    all_info: Sequence[tuple[bool, set[CmdClass]]],
    *,
    truncated: bool = False,
) -> list[DeterminismHit]:
    has_real_work = any(
        has_write or bool(classes - NON_MUTATING_CLASSES)
        for has_write, classes in all_info
    )
    substantial = has_real_work or truncated or rec.effective_turns > _MAX_SURVEY_TURNS
    by_kind: dict[PatternKind, list[str]] = {}
    for turn, (has_write, classes) in recent_pairs:
        if is_info_wake(turn, has_write, classes):
            continue
        if kind := mechanical_kind(has_write, classes):
            sample = turn.commands[0] if turn.commands else turn.prompt
            by_kind.setdefault(kind, []).append(sample)
    return [
        _make_hit(rec, role, kind, len(samples), samples[0])
        for kind, samples in sorted(by_kind.items())
        if not _skip_worker_brief_tail(kind, role, substantial, len(samples))
    ]


def evaluate_session(
    rec: SessionLike,
    activity: SessionActivity,
    *,
    cutoff: float | None = None,
) -> list[DeterminismHit]:
    """Flag unnecessary LLM usage patterns in one overseer or worker session."""
    if not activity.turns:
        return []
    role = classify_role(rec, activity)
    all_info = [turn_classes(turn) for turn in activity.turns]
    recent_pairs = [
        (turn, info)
        for turn, info in zip(activity.turns, all_info, strict=True)
        if cutoff is None or turn.timestamp is None or turn.timestamp >= cutoff
    ]
    if not recent_pairs:
        return []
    recent_turns = [pair[0] for pair in recent_pairs]
    recent_info = [pair[1] for pair in recent_pairs]
    if _is_short_readonly_survey(
        rec, role, recent_turns, all_info, truncated=activity.truncated
    ):
        sample = next((t.prompt for t in recent_turns if t.prompt), "")
        return [_make_hit(rec, role, "short-readonly-survey", 1, sample)]
    return [
        *_collect_wake_hits(rec, role, recent_turns, recent_info),
        *_collect_mech_hits(
            rec, role, recent_pairs, all_info, truncated=activity.truncated
        ),
    ]

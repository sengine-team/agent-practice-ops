"""Normalize Phase 1 session and activity measurements for dashboard SQLite."""

from __future__ import annotations

import math
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, TypedDict

from agent_ops import token_usage, usage_breakdowns
from agent_ops.dashboard_index_types import UsageFact

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence


from agent_ops.dashboard_turn_facts import transcript_activity as _activity
from agent_ops.dashboard_turn_facts import turn_facts as _turn_facts


class _SkillFields(TypedDict):
    plugin: str | None
    skill: str | None


def _event_at(value: object) -> float | None:
    stamp = token_usage.parse_timestamp(value)
    return stamp if stamp is not None and math.isfinite(stamp) else None


def _activity_facts(
    rec: token_usage.SessionRecord, scope: UsageFact
) -> Iterator[UsageFact]:
    activity = _activity(rec.host, Path(rec.transcript_path))
    if activity is None:
        return
    for i, (timestamp, skills) in enumerate(activity.prompts):
        if (stamp := _event_at(timestamp)) is not None:
            for j, skill in enumerate(skills):
                yield replace(
                    scope,
                    event_id=f"{scope.event_id}:prompt:{i}:{j}",
                    occurred_at=stamp,
                    **_skill_fields(skill),
                )
    for i, (timestamp, name, skill) in enumerate(activity.tools):
        if (stamp := _event_at(timestamp)) is not None:
            yield replace(
                scope,
                event_id=f"{scope.event_id}:tool:{i}",
                occurred_at=stamp,
                tool=name or "unknown",
                **_skill_fields(skill),
            )


def facts(
    rec: token_usage.SessionRecord, *, reread_transcript: bool = True
) -> Iterator[UsageFact]:
    scope = UsageFact(
        event_id=rec.session_key,
        occurred_at=0,
        host=rec.host,
        division=rec.division,
        repo=Path(rec.repo).name,
        model=rec.model or "unknown",
        session_id=rec.session_id or rec.session_key,
        role=usage_breakdowns.classify_role(
            mode=rec.mode, standing_role=rec.division, session_id=rec.session_id
        ),
    )
    turns = rec.turns
    if reread_transcript and any(turn.context is None for turn in turns):
        parsed = token_usage.parse_transcript(Path(rec.transcript_path), host=rec.host)
        if parsed.turns == turns:
            turns = parsed.turns
    yield from _session_turns(scope, turns)
    yield from _activity_facts(rec, scope)


def _session_turns(
    scope: UsageFact, turns: Sequence[token_usage.TurnUsage]
) -> Iterator[UsageFact]:
    peaks: dict[str, UsageFact] = {}
    for turn in turns:
        if (stamp := _event_at(turn.timestamp)) is None:
            continue
        event = replace(
            scope, event_id=f"{scope.event_id}:turn:{turn.index}", occurred_at=stamp
        )
        yield from _turn_facts(event, turn)
        if (peak := _context_fact(scope, turn, stamp)) is not None:
            prior = peaks.get(peak.event_id)
            if prior is None or (peak.context_tokens or 0) > (
                prior.context_tokens or 0
            ):
                peaks[peak.event_id] = peak
    yield from peaks.values()


def _context_fact(
    scope: UsageFact, turn: token_usage.TurnUsage, stamp: float
) -> UsageFact | None:
    context = turn.context_observation()
    if not context.turn_id or context.model_calls != 1 or context.input_tokens is None:
        return None
    return replace(
        scope,
        event_id=f"{scope.event_id}:context:{context.turn_id}",
        occurred_at=stamp,
        context_tokens=context.input_tokens,
        model=turn.model or scope.model,
    )


def _skill_fields(name: str) -> _SkillFields:
    plugin, sep, skill = name.partition("/")
    return {
        "plugin": plugin if sep else None,
        "skill": (skill if sep else name) or None,
    }

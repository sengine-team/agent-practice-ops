"""Whether a rotating leader moves to the engine agent-practice-quota-select picked."""

from __future__ import annotations

from agent_ops.jsontypes import JsonObject, is_list, loads_object

# A division leader changes engine on rotation only for a quota-select score lead this big
# (scores run 0 to 1); General Staff follows every pick. b-20261213-2206-3ee9.
DIVISION_SWITCH_MARGIN = 0.15


def clear_lead(reply: str, kind: str, previous: str, margin: float) -> bool:
    """True when a quota-select reply's ``kind`` clearly beats a leader's ``previous`` engine.

    ``previous`` must be skipped (out of quota) or score at least ``margin`` below
    ``kind``. An engine quota-select did not score has no score to beat, so it stays.
    The difference is rounded so 0.95 against 0.80 counts as the full 0.15.
    """
    raw = (loads_object(reply) or JsonObject()).get("scores")
    rows = [r for r in raw if isinstance(r, JsonObject)] if is_list(raw) else []
    by_agent = {r.get("agent"): r for r in rows}
    old, new = by_agent.get(previous), by_agent.get(kind)
    if old is None or old.get("skipped") is not None:
        return old is not None
    return new is not None and round(_value(new) - _value(old), 9) >= margin


def _value(row: JsonObject) -> float:
    value = row.get("value")
    return float(value) if isinstance(value, (int, float)) else 0.0

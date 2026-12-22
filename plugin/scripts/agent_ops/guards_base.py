"""Modes, caller roles, events and garden counts shared by the determinism guards."""

from __future__ import annotations

import collections
from typing import TYPE_CHECKING, Literal

from agent_ops import config, isolation, sidecars
from agent_ops.runs import log_event

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

    from agent_ops.jsontypes import JsonObject

GuardMode = Literal["enforce", "observe", "off"]
DENY = "guard-deny"
WOULD_DENY = "guard-would-deny"
ERROR = "guard-error"
EVENT_KINDS = (DENY, WOULD_DENY, ERROR)
_MODES: dict[object, GuardMode] = {m: m for m in ("enforce", "observe", "off")}


def mode(name: str, default: GuardMode = "enforce") -> GuardMode:
    """The owner's mode for guard ``name`` from ``[guards]``, else ``default``."""
    raw = config.load_config().guards.get(name, default)
    chosen = _MODES.get(raw)
    if chosen is None:
        log_event("config-error", key=f"guards.{name}", error=f"bad mode {raw!r}")
        return "enforce"
    return chosen


def division_of(environ: Mapping[str, str]) -> str:
    return (
        environ.get("AGENT_OPS_DIVISION", "").strip()
        or environ.get("AGENT_RUNS_DIVISION", "").strip()
    )


def role_of(environ: Mapping[str, str]) -> str:
    """``worker``, ``leader``, ``staff`` or ``exempt`` for the owner-question guard."""
    interactive = environ.get("AGENT_OPS_INTERACTIVE", "").strip() == "1"
    if interactive or sidecars.is_chat_session(environ):
        return "exempt"
    if environ.get("AGENT_OPS_DISPATCH_ID", "").strip():
        return "worker"
    if isolation.is_leader(environ):
        return "leader" if division_of(environ) else "staff"
    return "exempt"


def record(kind: str, guard: str, code: str, **fields: object) -> None:
    """Log one guard event in ``events.jsonl``; never raise."""
    try:
        log_event(kind, guard=guard, code=code, **fields)
    except OSError:
        return


def decide(
    guard: str,
    code: str,
    reason: str,
    fields: Mapping[str, object],
    mode_key: tuple[str, GuardMode] | None = None,
) -> str:
    """Apply the guard's mode to a refusal: log it and return the reason to enforce.

    ``mode_key`` reads another ``[guards]`` key and default instead of ``guard``.
    """
    key, default = mode_key or (guard, "enforce")
    chosen = mode(key, default) if reason else "off"
    if chosen == "off":
        return ""
    kind = ERROR if code == "error" else DENY if chosen == "enforce" else WOULD_DENY
    record(kind, guard, code, **fields)
    return reason if chosen == "enforce" else ""


def garden_lines(
    events: Iterable[JsonObject], cutoff: float, uncovered: Iterable[str] = ()
) -> list[str]:
    """Garden lines counting guard events per division, guard and code.

    ``uncovered`` names the hosts the owner-question guard does not cover yet.
    """
    counts: collections.Counter[str] = collections.Counter(
        f"{obj.get('kind')} [{obj.get('division') or 'general'}] "
        f"{obj.get('guard')}/{obj.get('code')}"
        for obj in events
        if obj.get("kind") in EVENT_KINDS and _stamp(obj) >= cutoff
    )
    lines = [f"events: {key} x{n}" for key, n in counts.most_common()]
    hosts = ", ".join(sorted(uncovered))
    if not lines or not hosts:
        return lines
    return [*lines, f"guards: owner-question guard does not cover {hosts} yet"]


def _stamp(obj: JsonObject) -> float:
    ts = obj.get("ts")
    return float(ts) if isinstance(ts, (int, float)) else float("inf")

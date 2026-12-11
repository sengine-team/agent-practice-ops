"""Shared wake delivery and deferral for standing desks."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from agent_ops import inbox_cutover
from agent_ops.commands import make_runner
from agent_ops.jsontypes import JsonObject, is_list, loads_object
from agent_ops.wake_scan import (
    STUCK_HANDOFF_SECONDS as STUCK_HANDOFF_SECONDS,
)
from agent_ops.wake_scan import (
    obsolete_decision_receipts as obsolete_decision_receipts,
)
from agent_ops.wake_scan import (
    resolve_state_dir as resolve_state_dir,
)
from agent_ops.wake_scan import (
    scan_stuck_handoffs as scan_stuck_handoffs,
)
from agent_ops.wake_scan import (
    stuck_handoff_findings as stuck_handoff_findings,
)

type WakeOutcome = Literal[
    "prompted", "started", "deferred", "blocked", "sleeping", "failed"
]

if TYPE_CHECKING:
    from agent_ops.commands import Runner


_LEGACY_WAKE_DEFERRED = "Herdr cannot safely submit automatic wakes to a composer"


@dataclass(frozen=True)
class WakeOptions:
    """Override the runner used to read Herdr state."""

    herdr: Runner | None = None


@dataclass(frozen=True)
class WakeResult:
    """Outcome of one state-gated wake attempt."""

    outcome: WakeOutcome
    agent: str
    status: str = ""
    detail: str = ""


def _list_agents(herdr: Runner | None) -> list[JsonObject] | None:
    runner = make_runner("herdr") if herdr is None else herdr
    res = runner(["agent", "list"])
    if res.returncode != 0:
        return None
    parsed = loads_object(res.stdout)
    result = parsed.get("result") if parsed is not None else None
    rows = result.get("agents") if isinstance(result, JsonObject) else None
    return [r for r in rows if isinstance(r, JsonObject)] if is_list(rows) else []


def _leader_alias(target: str, candidate: object) -> bool:
    if not isinstance(candidate, str):
        return False
    if target == "oversee":
        return candidate.startswith("oversee-")
    base, _, suffix = candidate.rpartition("-")
    return (
        target.startswith("ovr-")
        and base == target[:27]
        and len(suffix) == 4
        and suffix.isdecimal()
    )


def wake_agent(
    target_agent: str,
    body: str,
    *,
    division: str | None = None,
    wake_if_sleeping: bool = True,
    opts: WakeOptions | None = None,
) -> WakeResult:
    """Report a legacy wake deferral without submitting PTY input."""
    if inbox_cutover.fenced(target_agent, division=division):
        return WakeResult("deferred", target_agent, detail="Oversee inbox cutover")
    agents = _list_agents(opts.herdr if opts is not None else None)
    if agents is None:
        return WakeResult("deferred", target_agent, detail=_LEGACY_WAKE_DEFERRED)
    match = next((row for row in agents if row.get("name") == target_agent), None)
    if match is None:
        aliases = [
            row for row in agents if _leader_alias(target_agent, row.get("name"))
        ]
        if len(aliases) > 1:
            return WakeResult(
                "deferred", target_agent, detail="leader rotation in progress"
            )
        if aliases:
            match = aliases[0]
    if match is not None:
        raw_status = match.get("agent_status")
        status = raw_status.strip().lower() if isinstance(raw_status, str) else ""
        outcome: WakeOutcome = "blocked" if status == "blocked" else "deferred"
        return WakeResult(outcome, str(match["name"]), status, _LEGACY_WAKE_DEFERRED)
    if not wake_if_sleeping:
        return WakeResult("sleeping", target_agent)
    # Oversee startup also sends a PTY prompt, so it cannot be the fallback.
    return WakeResult("deferred", target_agent, detail=_LEGACY_WAKE_DEFERRED)

"""Stuck-handoff scanner for garden escalation."""

from __future__ import annotations

import os
import re
import time
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import handoffs
from agent_ops.jsontypes import is_list
from agent_ops.wake_notified import read_rows
from agent_ops.wake_pending import spent_reminders

if TYPE_CHECKING:
    from agent_ops.jsontypes import JsonObject

STUCK_HANDOFF_SECONDS = 1800.0
_stale_check: object = None


def obsolete_decision_receipts(state_dir: Path) -> set[str]:
    """Find handoffs that lost their purpose: cleared dialogs and spent reminders."""
    return spent_reminders(state_dir) | {
        value
        for row in read_rows(state_dir / "decisions.json")
        if row.get("cleared") is not None
        for key, value in row.items()
        if key.endswith("_receipt") and isinstance(value, str)
        if row.get("kind") == "unknown" or key.startswith(("review", "stale"))
    }


def resolve_state_dir(state_dir: Path | None = None) -> Path:
    """Return explicit ``state_dir``, ``AGENT_OPS_STATE_DIR``, or XDG state dir."""
    if state_dir is not None:
        return state_dir
    direct = os.environ.get("AGENT_OPS_STATE_DIR", "").strip()
    if direct:
        return Path(direct).expanduser()
    xdg = os.environ.get("XDG_STATE_HOME", "").strip()
    return (
        Path(xdg).expanduser() / "agent-ops"
        if xdg
        else Path.home() / ".local" / "state" / "agent-ops"
    )


_GARDEN_ESCALATION = "h-garden-esc-"
_GARDEN_DELIVERY = re.compile(
    r"^[^\n]*New handoff queued for division[^\n]*\n- h-garden-esc-"
)


def is_garden_escalation(receipt: object, message: object = None) -> bool:
    """Recognize an escalation handoff or the inbox notice delivering it."""
    if not isinstance(receipt, str):
        return False
    text = message if isinstance(message, str) else ""
    return receipt.startswith(_GARDEN_ESCALATION) or (
        receipt.startswith("h-message-") and bool(_GARDEN_DELIVERY.match(text))
    )


def _stuck_finding(
    entry: JsonObject, moment: float, max_age_s: float
) -> tuple[str, str] | None:
    if entry.get("done") is not None:
        return None
    delivered, runs = entry.get("delivered"), entry.get("runs")
    if (
        delivered is not None
        and is_list(runs)
        and any(isinstance(run, str) and run.strip() for run in runs)
    ):
        return None
    since = entry.get("created") if delivered is None else delivered
    if (
        isinstance(since, bool)
        or not isinstance(since, (int, float))
        or not moment - since >= max_age_s
    ):
        return None
    hid, div, title = entry.get("id"), entry.get("division"), entry.get("title")
    if isinstance(hid, str) and isinstance(div, str) and isinstance(title, str):
        if delivered is None:
            return div, f"handoff: stuck >30m [{div}] {hid} — {title}"
        # A directive never gets a run; name the clearing command so the finding
        # cannot recur unanswered pass after pass. `done` refuses an open rollout.
        return div, (
            f"handoff: delivered without action for 30m [{div}] {hid} — {title}"
            f" ({handoffs.clearing_step(entry)}, or link a run:"
            f" agent-ops start <length> <goal> --handoff {hid})"
        )
    return None


def stuck_handoff_findings(
    state_dir: Path | None = None,
    *,
    now: float | None = None,
    max_age_s: float = STUCK_HANDOFF_SECONDS,
) -> list[tuple[str, str]]:
    """Return each stalled handoff finding with its owning division."""
    moment = time.time() if now is None else now
    state = resolve_state_dir(state_dir)
    obsolete = obsolete_decision_receipts(state)
    found = [
        item
        for path in sorted((state / "handoffs").glob("*.json"))
        for entry in read_rows(path)
        if not is_garden_escalation(entry.get("id"), entry.get("message"))
        and (item := _stuck_finding(entry, moment, max_age_s)) is not None
        and str(entry["id"]) not in obsolete
    ]
    found.extend(stale_message_findings(state, now=moment))
    return found


def register_stale_check(check: object) -> None:
    global _stale_check
    _stale_check = check


def _stale_scan(escalate: bool, now: float | None, root: Path | None) -> object | None:
    check = _stale_check
    return check(escalate=escalate, now=now, root=root) if callable(check) else None


def stale_message_findings(
    state: Path, *, now: float | None = None
) -> list[tuple[str, str]]:
    scan = _stale_scan(False, now, state)
    if scan is None:
        return []
    findings = getattr(scan, "findings", ())
    errors = getattr(scan, "errors", ())
    return [("oversee", line) for line in (*findings, *errors)]


def escalate_stale_messages(*, escalate: bool = True, now: float | None = None) -> None:
    _ = _stale_scan(escalate, now, None)


def stale_message_lines(*, escalate: bool, now: float) -> tuple[str, ...]:
    scan = _stale_scan(escalate, now, None)
    if scan is None:
        return ()
    return (*getattr(scan, "findings", ()), *getattr(scan, "errors", ()))


def scan_stuck_handoffs(
    state_dir: Path | None = None,
    *,
    now: float | None = None,
    max_age_s: float = STUCK_HANDOFF_SECONDS,
) -> list[str]:
    """Return garden finding lines for stalled handoffs."""
    return [
        line
        for _, line in stuck_handoff_findings(state_dir, now=now, max_age_s=max_age_s)
    ]

"""Read a worker's Herdr pane for background work and agent status.

Claude, Codex, Grok and Antigravity print running background work in the footer
under the prompt, for example ``1 shell, 2 monitors still running``, ``Waiting
for 1 background agent to finish``, ``1 background terminal running`` or
``1 task(s) · /tasks``. Claude's ``← N agents`` stays after its agents finish,
so a bare agent count never counts.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from agent_ops.commands import TIMED_OUT
from agent_ops.jsontypes import JsonObject, loads_object
from agent_ops.stop_transcript import text_field

if TYPE_CHECKING:
    from agent_ops.commands import Runner

GONE = "gone"
_FOOTER_LINES = 12
_BACKGROUND_RE = re.compile(
    r"\b[1-9]\d* (?:shells?|monitors?|local agents?|task\(s\))"
    r"(?=\s*(?:·|\||$|still running\b|running\b))"
    r"|\b[1-9]\d* tasks?(?=\s*·\s*/tasks\b)"
    r"|\b[1-9]\d* background (?:tasks?|terminals?|agents?|jobs?|shells?|processes)\b"
    r"|\bwaiting for [1-9]\d* background\b",
    re.IGNORECASE | re.MULTILINE,
)


def shows_background_work(visible: str) -> bool:
    """True when a pane's last visible footer lines report a running background task."""
    lines = [line for line in visible.splitlines() if line.strip()]
    return _BACKGROUND_RE.search("\n".join(lines[-_FOOTER_LINES:])) is not None


def pane_shows_background_work(herdr: Runner, pane_id: str) -> bool:
    """Read the pane's visible screen and check its footer for background work."""
    res = herdr(["agent", "read", pane_id, "--source", "visible"])
    return res.returncode == TIMED_OUT or (
        res.returncode == 0 and shows_background_work(res.stdout)
    )


def _child(row: JsonObject | None, key: str) -> JsonObject | None:
    v = row.get(key) if row is not None else None
    return v if isinstance(v, JsonObject) else None


def pane_status(herdr: Runner, pane_id: str) -> str:
    """The pane's agent status, ``gone`` when Herdr no longer has it, or empty."""
    reply = loads_object(herdr(["pane", "get", pane_id]).stdout)
    if text_field(_child(reply, "error"), "code") == "pane_not_found":
        return GONE
    return text_field(_child(_child(reply, "result"), "pane"), "agent_status")

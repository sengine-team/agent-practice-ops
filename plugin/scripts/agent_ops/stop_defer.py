"""Hold a worker's end-of-turn notice while it still has background work running.

A dispatched worker that ends a turn without a brief gets an automatic notice.
A worker that ended its turn only to wait on a background shell, Monitor or
subagent is still working, so the Stop hook holds the notice instead: Claude's
transcript lists the live tasks, and any host's pane footer can show them. When
the work finishes the host starts a new turn, and its Stop decides again.
Each held Stop restarts the hold's clock, so only a quiet worker times out.
``recheck`` runs from ``agent-ops clean`` and files a held notice once the
worker is idle with nothing running, its pane is gone, or it has waited too long.
"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

from agent_ops.divisions import StateReadError
from agent_ops.stop_held import HeldStop, has_brief, swap
from agent_ops.stop_held import recheck as recheck
from agent_ops.stop_pane import pane_shows_background_work
from agent_ops.stop_pane import shows_background_work as shows_background_work

if TYPE_CHECKING:
    from collections.abc import Mapping

    from agent_ops import briefs
    from agent_ops.commands import Runner


def background_reason(item: HeldStop, herdr: Runner, now: float) -> str:
    """Why the worker still has background work, or empty when nothing runs."""
    from agent_ops.stop_transcript import transcript_reason

    if reason := transcript_reason(item.transcript, now):
        return reason
    if item.pane_id and pane_shows_background_work(herdr, item.pane_id):
        return "pane footer shows background work"
    return ""


def _stopping(
    payload: Mapping[str, object], environ: Mapping[str, str], now: float
) -> HeldStop:
    transcript = payload.get("transcript_path") or payload.get("transcriptPath")
    return HeldStop(
        dispatch_id=environ.get("AGENT_OPS_DISPATCH_ID", "").strip(),
        division=(
            environ.get("AGENT_OPS_DIVISION", "").strip()
            or environ.get("AGENT_RUNS_DIVISION", "").strip()
        ),
        repo=environ.get("AGENT_OPS_REPO", "").strip(),
        pane_id=environ.get("HERDR_PANE_ID", "").strip(),
        transcript=transcript if isinstance(transcript, str) else "",
        since=now,
    )


def on_stop(
    payload: Mapping[str, object],
    environ: Mapping[str, str],
    now: float,
    herdr: Runner | None = None,
) -> briefs.Brief | None:
    """File the end-of-turn notice, or hold it while background work runs."""
    if environ.get("AGENT_OPS_CHAT_SUBJECT", "").strip():
        return None
    item = _stopping(payload, environ, now)
    if not item.dispatch_id or not item.division:
        return None
    if has_brief(item):
        _ = swap(item, None)
        return None
    from agent_ops.commands import make_runner

    runner = make_runner("herdr", seconds=3.0) if herdr is None else herdr
    reason = background_reason(item, runner, now)
    # A notice that cannot be held is filed now rather than lost.
    if reason and swap(item, replace(item, reason=reason)):
        return None
    from agent_ops import briefs

    try:
        filed = briefs.auto_brief_on_stop(environ, now=now)
    except StateReadError as exc:
        # Keep the notice held, so a later sweep files it once the file is repaired.
        _ = swap(item, replace(item, reason="brief file unreadable"))
        briefs.report_unreadable(exc)
        return None
    _ = swap(item, None)
    return filed

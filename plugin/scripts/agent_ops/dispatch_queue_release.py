"""Admit a single owner-approved queue row without clearing any pause."""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass, replace

from agent_ops import dispatch_queue_store as store
from agent_ops import division_pause, divisions
from agent_ops.jsontypes import JsonObject


def approval_text(entry: store.QueuedDispatch) -> str:
    """Bind the owner answer to one launch request and this pause interval."""
    pauses = divisions.read_json_list(divisions.state_path() / division_pause.STORE)
    starts = [r.get("since") for r in pauses if r.get("division") == entry.division]
    if len(starts) != 1 or not isinstance(starts[0], (float, int)) or starts[0] <= 0:
        raise ValueError("Expected a current owner pause for the division")
    row = replace(
        entry,
        launching_pid=0,
        launching_at=0.0,
        wait_briefed=False,
        last_reason="",
        last_attempt_at=0.0,
    )
    data = json.dumps([starts[0], row.to_json()], sort_keys=True)
    return f"Run only {entry.id} {hashlib.sha256(data.encode()).hexdigest()}"


@dataclass(frozen=True)
class Release:
    entry: store.QueuedDispatch
    decision: str

    def permits(self, queued: str, division: str) -> bool:
        if queued != self.entry.id or division != self.entry.division:
            return False
        if divisions.require_orchestrator(os.environ):
            return False
        rows = divisions.read_json_list(divisions.state_path() / "decisions.json")
        records = [r for r in rows if r.get("id") == self.decision]
        if len(records) != 1:
            return False
        row = records[0]
        stamp = row.get("approval")
        try:
            text = approval_text(self.entry)
        except ValueError:
            return False
        return bool(
            row.get("division") in {division, divisions.OVERSEE_DIVISION}
            and isinstance(stamp, JsonObject)
            and stamp.get("tier") == "owner"
            and row.get("answered")
            and row.get("answer") == text
            and not row.get("withdrawal")
        )

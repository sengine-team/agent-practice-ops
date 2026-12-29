"""Retry a known transient executor failure in managed Herdr panes."""

from __future__ import annotations

import logging
import os
from typing import TYPE_CHECKING

from agent_ops import briefs, division_pause, divisions
from agent_ops.commands import make_runner
from agent_ops.decision_dialog import field
from agent_ops.decision_scan import rows_for
from agent_ops.executor_error_screen import fingerprint, has_completed_output
from agent_ops.executor_panes import (
    RECOVERY_STORE,
    read_screen,
    recovery_owner,
    still_current,
)
from agent_ops.herdr_launch import prompt_agent
from agent_ops.jsontypes import JsonObject

if TYPE_CHECKING:
    from pathlib import Path

    from agent_ops.commands import Runner

_BACKOFF = (60, 120, 240)
_MAX_READS = 12
_TICK_SECONDS = 30
_LOG = logging.getLogger(__name__)


def _blocker(owner: str, pane: str, key: str, state: Path, now: float) -> None:
    title = f"Executor recovery exhausted in {pane}"
    summary = (
        f"Herdr pane {pane} still shows an agy executor or API error after "
        f"{len(_BACKOFF)} automatic continue attempts. Inspect the pane and host "
        f"before resuming. Incident {key}."
    )
    item = briefs.BriefInput(owner, title, summary, severity="blocker")
    _ = briefs.file_or_escalate(
        owner,
        title,
        lambda: briefs.add_brief(item, now=now, state_dir=state, reuse_open=True),
        summary,
    )


class _Recovery:
    def __init__(self, run: Runner, state: Path, now: float) -> None:
        self.run: Runner = run
        self.path: Path = state / RECOVERY_STORE
        self.now: float = now
        self.records: dict[str, JsonObject] = {}

    def save(self) -> None:
        divisions.write_json_list(self.path, list(self.records.values()))

    def observe(self, row: JsonObject, owner: str) -> None:
        pane, terminal = field(row, "pane_id"), field(row, "terminal_id")
        screen = read_screen(self.run, pane)
        if screen is None:
            return
        error = fingerprint(screen)
        if not error:
            self._retire_recovered(row, screen)
            return
        previous = self.records.get(
            terminal, JsonObject(terminal=terminal, fingerprint=error)
        )
        seq = row.get("state_change_seq")
        if (
            "first_seen" not in previous
            or previous.get("error_seq") != seq
            or previous.get("owner") != owner
        ):
            previous.update(first_seen=self.now, error_seq=seq, owner=owner)
            self.records[terminal] = previous
            self.save()
        attempts = previous.get("attempts", 0)
        due = previous.get("due", 0)
        if (
            previous.get("escalated") is True
            or not isinstance(attempts, int)
            or attempts < 0
        ):
            return
        if not isinstance(due, (int, float)) or self.now < due:
            return
        self._recover(row, owner, attempts, previous)

    def _retire_recovered(self, row: JsonObject, screen: str) -> None:
        terminal = field(row, "terminal_id")
        completed = row.get("completion_seq")
        done = row.get("agent_status") == "done" and has_completed_output(screen)
        record = self.records.get(terminal)
        if record is None:
            return
        if done and isinstance(completed, int) and _completed_after(completed, record):
            del self.records[terminal]
            self.save()
        elif record.pop("first_seen", None) is not None:
            self.save()

    def _recover(
        self, row: JsonObject, owner: str, attempts: int, record: JsonObject
    ) -> None:
        pane, terminal = field(row, "pane_id"), field(row, "terminal_id")
        if not still_current(self.run, pane, row):
            return
        record["observed_seq"] = row.get("state_change_seq")
        if attempts >= len(_BACKOFF):
            _blocker(
                owner,
                pane,
                f"{terminal}/{field(record, 'fingerprint')}",
                self.path.parent,
                self.now,
            )
            record["escalated"] = True
        else:
            record["attempts"] = attempts + 1
            record["due"] = self.now + _BACKOFF[attempts]
        self.save()
        # A timeout can leave delivery ambiguous. Reserve the attempt before sending.
        if attempts < len(_BACKOFF) and prompt_agent(self.run, pane, "continue"):
            _LOG.warning("Executor recovery nudge failed for pane %s", pane)


def _completed_after(completed: int, record: JsonObject) -> bool:
    previous = record.get("observed_seq")
    return isinstance(previous, int) and previous < completed


def scan(run: Runner, state: Path, *, now: float) -> bool:
    """Run one bounded recovery pass using the local Herdr inventory."""
    recovery = _Recovery(run, state, now)
    with divisions.file_lock(recovery.path):
        agents, spaces = rows_for(run, "agent"), rows_for(run, "workspace")
        if agents is None or spaces is None:
            return False
        config = divisions.load_divisions()
        held = division_pause.paused()
        labels = {field(row, "workspace_id"): field(row, "label") for row in spaces}
        terminals = {field(row, "terminal_id") for row in agents} - {""}
        saved = divisions.read_json_list_strict(recovery.path)
        recovery.records = {
            field(record, "terminal"): record
            for record in saved
            if field(record, "terminal") in terminals
        }
        if len(recovery.records) != len(saved):
            recovery.save()
        targets = [
            (row, owner)
            for row in agents
            if field(row, "terminal_id")
            and field(row, "pane_id")
            and (
                owner := recovery_owner(
                    row, labels.get(field(row, "workspace_id"), ""), config
                )
            )
            and owner not in held
        ]
        targets.sort(key=lambda item: field(item[0], "pane_id"))
        offset = (int(now // _TICK_SECONDS) * _MAX_READS) % max(1, len(targets))
        for row, owner in (targets[offset:] + targets[:offset])[:_MAX_READS]:
            recovery.observe(row, owner)
    return True


def tick(now: float) -> int:
    """Run the scheduled scan as an orchestrator."""
    if reason := divisions.require_orchestrator(os.environ):
        _LOG.error("%s", reason)
        return 1
    return int(
        not scan(make_runner("herdr", seconds=0.75), divisions.state_path(), now=now)
    )

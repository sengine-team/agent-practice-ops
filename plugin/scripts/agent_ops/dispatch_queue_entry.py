"""Dispatch queue entry."""

from __future__ import annotations

import os
from dataclasses import dataclass, field

from agent_ops.priority import effective

STALE_LAUNCH_S = 600.0


@dataclass(frozen=True)
class QueuedDispatch:
    """One dispatch request waiting for a slot, with everything needed to launch it."""

    id: str
    queued_at: float
    repo: str
    task: str
    mode: str
    division: str
    kind: str = ""
    name: str = ""
    model: str = ""
    strength: str = ""
    effort: str = ""
    machine: str = ""
    workload: str = ""
    gpu: float = 0.0
    profile: str = ""
    permissions: str = ""
    reason: str = ""
    env: dict[str, str] = field(default_factory=dict[str, str])
    wait_briefed: bool = False
    priority: int = 1
    launching_pid: int = 0
    launching_at: float = 0.0
    stale_briefed: bool = False
    hold_reason: str = ""
    supersedes: tuple[str, ...] = ()
    design: str = ""
    scope: str = ""
    design_required: bool = False
    codex_config: list[str] = field(default_factory=list[str])
    reserved_dispatch: str = ""
    oversee_scope: str = ""

    write_paths: tuple[str, ...] = ()
    plan: tuple[str, ...] = ()
    unit: tuple[str, ...] = ()

    last_reason: str = ""
    last_attempt_at: float = 0.0

    @property
    def wait_reason(self) -> str:
        return self.last_reason or self.reason

    def to_json(self) -> dict[str, object]:
        """Encode the row, preserving marker absence for legacy entries."""
        row: dict[str, object] = vars(self).copy()
        row["env"] = self.env.copy()
        row["codex_config"] = self.codex_config.copy()
        if not self.last_reason and not self.last_attempt_at:
            del row["last_reason"], row["last_attempt_at"]
        if len(self.supersedes) <= 1:
            row["supersedes"] = next(iter(self.supersedes), "")
        optional = ("write_paths", "plan", "unit", "design_required", "codex_config")
        for field_name in optional:
            if not row[field_name]:
                del row[field_name]
        return row

    def stale(self, now: float) -> bool:
        """A launch mark whose process is gone or that outlived ``STALE_LAUNCH_S``."""
        if not self.launching_pid:
            return False
        try:
            os.kill(self.launching_pid, 0)
        except ProcessLookupError:
            return True
        except PermissionError:
            pass
        return now - self.launching_at > STALE_LAUNCH_S


def aged(entry: QueuedDispatch, now: float) -> int:
    """The entry's priority rank after aging; 0 is highest."""
    return effective(entry.priority, now - entry.queued_at)


def position(entry: QueuedDispatch, queue: list[QueuedDispatch]) -> int:
    """Return the position where the entry joins the aged priority order."""
    now = entry.queued_at
    key = (aged(entry, now), now)
    return 1 + sum((aged(row, now), row.queued_at) < key for row in queue)

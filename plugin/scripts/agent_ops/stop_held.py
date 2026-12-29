"""Store end-of-turn notices held for background work, and file them once it ends.

``agent-ops clean`` calls ``recheck`` on every sweep. A held notice is filed
when the worker's pane is gone, when it sits idle with no background work in
its transcript, footer or child processes, or after ``MAX_HOLD_SECONDS``. It is
dropped without a notice once the worker files its own brief.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING

from agent_ops import (
    divisions,
)
from agent_ops.stop_pane import GONE, pane_status

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from agent_ops.commands import Runner
    from agent_ops.jsontypes import JsonObject

MAX_HOLD_SECONDS = 6 * 3600
_HOLD_FILE = "stop-held.json"
_ENDED = frozenset({GONE, "exited", "stopped"})


@dataclass(frozen=True)
class HeldStop:
    """One end-of-turn notice held while the worker's background work runs."""

    dispatch_id: str
    division: str
    repo: str = ""
    pane_id: str = ""
    transcript: str = ""
    reason: str = ""
    since: float = 0.0

    @property
    def notice_env(self) -> dict[str, str]:
        """The environment ``briefs.auto_brief_on_stop`` reads for this worker."""
        return {
            "AGENT_OPS_DISPATCH_ID": self.dispatch_id,
            "AGENT_OPS_DIVISION": self.division,
            "AGENT_OPS_REPO": self.repo,
        }


def hold_path() -> Path:
    """Where held end-of-turn notices are kept."""
    return divisions.state_path() / _HOLD_FILE


def _from_row(row: JsonObject) -> HeldStop:
    since = row.get("since")
    from agent_ops.stop_transcript import text_field

    return HeldStop(
        dispatch_id=text_field(row, "dispatch_id"),
        division=text_field(row, "division"),
        repo=text_field(row, "repo"),
        pane_id=text_field(row, "pane_id"),
        transcript=text_field(row, "transcript"),
        reason=text_field(row, "reason"),
        since=float(since) if isinstance(since, (int, float)) else 0.0,
    )


def load(path: Path) -> list[HeldStop]:
    """Read held notices, skipping rows without a dispatch or division."""
    rows = (_from_row(row) for row in divisions.read_json_list_strict(path))
    return [item for item in rows if item.dispatch_id and item.division]


def _report(exc: divisions.StateReadError) -> None:
    from agent_ops import briefs

    briefs.report_unreadable(exc)


def _rewrite(change: Callable[[list[HeldStop]], list[HeldStop]]) -> bool:
    """Save a changed hold list; report a bad store after releasing its lock."""
    path = hold_path()
    try:
        with divisions.file_lock(path):
            divisions.write_json_list(path, [asdict(i) for i in change(load(path))])
    except divisions.StateReadError as exc:
        _report(exc)
        return False
    return True


def swap(item: HeldStop, keep: HeldStop | None) -> bool:
    """Replace any held notice for ``item``'s dispatch with ``keep``."""

    def change(held: list[HeldStop]) -> list[HeldStop]:
        rest = [i for i in held if i.dispatch_id != item.dispatch_id]
        return [*rest, keep] if keep else rest

    return _rewrite(change)


def _file_held(item: HeldStop, now: float) -> bool:
    """File one held notice; a bad queue keeps this one and lets the rest go on."""
    from agent_ops import briefs

    try:
        _ = briefs.auto_brief_on_stop(item.notice_env, now=now)
    except divisions.StateReadError as exc:
        _report(exc)
        return False
    return True


def has_brief(item: HeldStop) -> bool:
    """True when the worker's division already has any brief for its dispatch."""
    from agent_ops import briefs

    found = briefs.list_briefs(item.division, include_resolved=True)
    return any(b.run_id == item.dispatch_id for b in found)


def _still_held(
    item: HeldStop, herdr: Runner, live_work: Callable[[str], bool], now: float
) -> bool:
    """Whether the worker may still be waiting on background work.

    ``since`` is the last turn end that saw background work, so a worker that
    keeps waking for its tasks is never capped. An empty status means Herdr did
    not answer, so only the footer, child and transcript checks decide.
    """
    status = pane_status(herdr, item.pane_id) if item.pane_id else ""
    if status == "working":
        return True
    if status in _ENDED or now - item.since > MAX_HOLD_SECONDS:
        return False
    if item.pane_id and live_work(item.pane_id):
        return True
    from agent_ops.stop_transcript import transcript_reason

    return bool(transcript_reason(item.transcript, now))


def recheck(
    herdr: Runner,
    live_work: Callable[[str], bool],
    now: float,
    *,
    dry_run: bool = False,
) -> list[str]:
    """File held notices whose worker has finished its background work."""
    path = hold_path()
    try:
        with divisions.file_lock(path):
            held = load(path)
    except divisions.StateReadError as exc:
        _report(exc)
        return []
    done: list[HeldStop] = []
    lines: list[str] = []
    for item in held:
        if has_brief(item):
            done.append(item)
        elif _still_held(item, herdr, live_work, now):
            continue
        elif dry_run:
            lines.append(f"would file held stop notice for {item.dispatch_id}")
        elif _file_held(item, now):
            lines.append(f"filed held stop notice for {item.dispatch_id}")
            done.append(item)
    if done and not dry_run:
        _ = _rewrite(lambda rows: [i for i in rows if i not in done])
    return lines

"""Persistence, worker briefs, and Herdr status parsing for build worktrees."""

from __future__ import annotations

import os
import re
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from agent_ops import briefs, divisions
from agent_ops.jsontypes import JsonObject, is_list, loads_object

if TYPE_CHECKING:
    from agent_ops.commands import Runner

WorktreeStatus = Literal["active", "merged", "conflict", "failed"]
IntegrateOutcome = Literal[
    "merged", "conflict", "failed", "deferred", "pending", "missing"
]
INTEGRATION_BLOCKER_PREFIX = "Dispatch integration deferred for "
_GATE_PASS = re.compile(r"\A(?!.*gate: fail).*gate: pass", re.IGNORECASE | re.DOTALL)
_NO_REPORT = briefs.Brief("", "", "", "", "decision", 0.0, resolved=0.0)
_STORE_FILENAME = "dispatch-worktrees.json"
_FINISHED: dict[str, WorktreeStatus] = {
    "merged": "merged",
    "conflict": "conflict",
    "failed": "failed",
}


@dataclass(frozen=True)
class DispatchWorktree:
    """Tracked git worktree metadata for a ``dispatch --mode build`` worker."""

    dispatch_id: str
    division: str
    repo: str
    worktree: str
    branch: str
    base_commit: str
    agent: str
    created_at: float
    status: WorktreeStatus = "active"
    conflict_files: tuple[str, ...] = ()
    brief_id: str = ""

    def result(
        self, outcome: IntegrateOutcome, detail: str = "", *, brief_id: str = ""
    ) -> IntegrateResult:
        return IntegrateResult(
            self.dispatch_id,
            outcome,
            self.branch,
            self.repo,
            brief_id=brief_id,
            detail=detail,
        )


@dataclass(frozen=True)
class IntegrateResult:
    """Outcome of attempting to integrate one completed build worktree."""

    dispatch_id: str
    outcome: IntegrateOutcome
    branch: str
    repo: str
    conflict_files: tuple[str, ...] = ()
    brief_id: str = ""
    detail: str = ""


def is_integration_blocker(brief: briefs.Brief) -> bool:
    return (
        brief.severity == "blocker"
        and brief.title == f"{INTEGRATION_BLOCKER_PREFIX}{brief.repo}"
    )


def worker_reports(
    state_dir: Path | None, division: str | None = None
) -> list[briefs.Brief]:
    """Return manually filed worker results, newest first."""
    return [
        brief
        for brief in briefs.list_briefs(
            division, include_resolved=True, state_dir=state_dir
        )
        if brief.is_worker_result and not is_integration_blocker(brief)
    ]


def gate_readiness(
    rec: DispatchWorktree, state_dir: Path | None
) -> IntegrateResult | None:
    """Hold the merge until an ``info`` brief says ``gate: pass`` and no hold is open.

    An open ``decision`` or ``blocker`` brief for the run sorts first and holds it.
    """
    reports = sorted(
        (b for b in worker_reports(state_dir) if b.run_id == rec.dispatch_id),
        key=lambda b: (
            b.severity == "info" or b.resolved is not None,
            b.severity == "decision",
            b.division != rec.division,
        ),
    )
    head = next(iter(reports), _NO_REPORT)
    if head.severity == "info" and _GATE_PASS.search(f"{head.title}\n{head.summary}"):
        return None
    held = head.severity != "info" and head.resolved is None
    why = f"open {head.severity} brief" if held else "no 'gate: pass' info brief"
    return rec.result(
        "pending", f"waiting for worker gate brief ({why})", brief_id=head.id
    )


def _store_path(state_dir: Path | None = None) -> Path:
    if state_dir is not None:
        return state_dir / _STORE_FILENAME
    direct = os.environ.get("AGENT_OPS_STATE_DIR", "").strip()
    base = Path(direct).expanduser() if direct else divisions.state_path()
    return base / _STORE_FILENAME


def _str_field(row: JsonObject, key: str) -> str:
    val = row.get(key)
    return val if isinstance(val, str) else ""


def _parse_status(raw: str) -> WorktreeStatus:
    return _FINISHED.get(raw, "active")


def _decode(row: JsonObject) -> DispatchWorktree | None:
    keys = ("dispatch_id", "repo", "worktree", "branch", "base_commit")
    did, repo, wt, br, base = (_str_field(row, k) for k in keys)
    ts = row.get("created_at")
    if not (did and repo and wt and br and base):
        return None
    if isinstance(ts, bool) or not isinstance(ts, (int, float)):
        return None
    raw_c = row.get("conflict_files")
    cfiles = tuple(x for x in raw_c if isinstance(x, str)) if is_list(raw_c) else ()
    return DispatchWorktree(
        did,
        _str_field(row, "division"),
        repo,
        wt,
        br,
        base,
        _str_field(row, "agent"),
        float(ts),
        _parse_status(_str_field(row, "status")),
        cfiles,
        _str_field(row, "brief_id"),
    )


def load_worktrees(state_dir: Path | None = None) -> list[DispatchWorktree]:
    """Load tracked build-dispatch worktrees from ``dispatch-worktrees.json``."""
    rows = divisions.read_json_list(_store_path(state_dir))
    return [item for row in rows if (item := _decode(row)) is not None]


def upsert_record(record: DispatchWorktree, state_dir: Path | None = None) -> None:
    """Atomically upsert ``record`` in ``dispatch-worktrees.json``."""
    target = _store_path(state_dir)
    with divisions.file_lock(target):
        existing = [
            item
            for row in divisions.read_json_list(target)
            if (item := _decode(row)) is not None
            and item.dispatch_id != record.dispatch_id
        ]
        existing.append(record)
        divisions.write_json_list(target, [asdict(item) for item in existing])


def live_agent_statuses(herdr_run: Runner) -> dict[str, str] | None:
    """Return ``{agent_name: status}`` from ``herdr agent list``, or None on error."""
    res = herdr_run(["agent", "list"])
    if res.returncode != 0:
        return None
    parsed = loads_object(res.stdout)
    result = parsed.get("result") if parsed is not None else None
    agents = result.get("agents") if isinstance(result, JsonObject) else None
    if not is_list(agents):
        return {}
    statuses: dict[str, str] = {}
    for row in agents:
        if isinstance(row, JsonObject) and (who := _str_field(row, "name")):
            statuses[who] = _str_field(row, "agent_status").lower()
    return statuses

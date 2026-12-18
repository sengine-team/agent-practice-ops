"""Persistence, worker briefs, and Herdr status parsing for build worktrees."""

from __future__ import annotations

import fcntl
import hashlib
import os
import re
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from agent_ops import briefs, divisions
from agent_ops.jsontypes import JsonObject, is_list

if TYPE_CHECKING:
    from collections.abc import Generator

    from agent_ops.commands import Runner

WorktreeStatus = Literal["active", "merged", "conflict", "failed", "reaped", "returned"]
IntegrateOutcome = Literal[
    "merged", "conflict", "failed", "deferred", "pending", "missing"
]
_STORE_FILENAME = "dispatch-worktrees.json"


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
    goal: str = ""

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
            division=self.division,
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
    division: str = ""


def is_integration_blocker(brief: briefs.Brief) -> bool:
    return brief.is_integration_blocker


def worker_reports(
    state_dir: Path | None, division: str | None = None
) -> list[briefs.Brief]:
    """Return manually filed worker results, newest first."""
    rows = briefs.list_briefs(
        division, include_resolved=True, include_archived=True, state_dir=state_dir
    )
    return [b for b in rows if b.is_worker_result and not is_integration_blocker(b)]


def state_root(state_dir: Path | None = None) -> Path:
    """Resolve the effective Agent Ops state directory for worktree records."""
    if state_dir is not None:
        return state_dir
    direct = os.environ.get("AGENT_OPS_STATE_DIR", "").strip()
    return Path(direct).expanduser() if direct else divisions.state_path()


def _store_path(state_dir: Path | None = None) -> Path:
    return state_root(state_dir) / _STORE_FILENAME


def _str_field(row: JsonObject, key: str) -> str:
    val = row.get(key)
    return val if isinstance(val, str) else ""


def _parse_status(raw: str) -> WorktreeStatus:
    match raw:
        case "merged" | "conflict" | "failed" | "reaped" | "returned":
            return raw
        case _:
            return "active"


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
        _str_field(row, "goal"),
    )


def load_worktrees(state_dir: Path | None = None) -> list[DispatchWorktree]:
    """Load tracked build-dispatch worktrees from ``dispatch-worktrees.json``."""
    rows = divisions.read_json_list(_store_path(state_dir))
    return [item for row in rows if (item := _decode(row)) is not None]


def upsert_record(record: DispatchWorktree, state_dir: Path | None = None) -> None:
    """Atomically upsert ``record`` in ``dispatch-worktrees.json``."""
    target = _store_path(state_dir)
    with divisions.file_lock(target):
        fields = asdict(record)
        kept: list[JsonObject] = []
        for row in divisions.read_json_list(target):
            if row.get("dispatch_id") == record.dispatch_id:
                fields = {**row, **fields}
            else:
                kept.append(row)
        divisions.write_json_list(target, [*kept, fields])


def goal_text(task: str, limit: int = 120) -> str:
    """Return the task's first sentence, capped at ``limit`` characters."""
    text = " ".join(task.split())
    match = re.search(r"[.!?](\s|$)", text)
    first = text[: match.start() + 1] if match else text
    return first if len(first) <= limit else first[: limit - 1].rstrip() + "…"


def finish_records(
    ids: str | frozenset[str], status: WorktreeStatus, state_dir: Path | None
) -> None:
    """Set the terminal status on existing active or conflicted rows."""
    if not ids:
        return
    keys = frozenset({ids}) if isinstance(ids, str) else ids
    divisions.patch_json_list(
        _store_path(state_dir),
        lambda row: (
            _str_field(row, "dispatch_id") in keys
            and row.get("status", "active") in ("active", "conflict")
        ),
        {"status": status},
    )


def live_agent_statuses(herdr_run: Runner) -> dict[str, str] | None:
    """Return ``{agent_name: status}`` from ``herdr agent list``, or None on error."""
    res = herdr_run(["agent", "list"])
    if res.returncode != 0:
        return None
    return {
        who: raw.lower() if isinstance(raw := row.get("agent_status"), str) else ""
        for row in divisions.live_agents(res)
        if isinstance(who := row.get("name"), str) and who
    }


@contextmanager
def dispatch_lock(
    repo: Path, state_dir: Path | None = None, *, fail_fast: bool = False
) -> Generator[None]:
    """Serialize dispatch launch and landing decisions for one repository."""
    state = state_root(state_dir)
    key = hashlib.sha256(str(repo.resolve()).encode()).hexdigest()
    path = state / "locks" / f"dispatch-{key}.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+", encoding="utf-8") as handle:
        flags = fcntl.LOCK_EX | (fcntl.LOCK_NB if fail_fast else 0)
        fcntl.flock(handle.fileno(), flags)
        yield

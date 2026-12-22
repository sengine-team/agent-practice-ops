"""Dispatch worktree codec."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from agent_ops.jsontypes import JsonObject, is_list

WorktreeStatus = Literal[
    "active", "merged", "conflict", "failed", "reaped", "returned", "reverted"
]

IntegrateOutcome = Literal[
    "merged", "conflict", "failed", "deferred", "pending", "missing", "reverted"
]


@dataclass(frozen=True)
class RecoveryRequest:
    repo: str
    division: str
    failed: str
    log: str

    key: str
    goal: str
    dispatch_id: str = ""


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
    scope: str = ""
    design: str = ""
    plan_links: tuple[tuple[str, str], ...] = ()
    write_paths: tuple[str, ...] = ()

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
    recovery: RecoveryRequest | None = None


def str_field(row: JsonObject, key: str) -> str:
    val = row.get(key)
    return val if isinstance(val, str) else ""


def _parse_status(raw: str) -> WorktreeStatus:
    match raw:
        case "merged" | "conflict" | "failed" | "reaped" | "returned" | "reverted":
            return raw
        case _:
            return "active"


def parse_plan_links(raw: object) -> tuple[tuple[str, str], ...]:
    return (
        tuple((str(p[0]), str(p[1])) for p in raw if is_list(p) and len(p) == 2)
        if is_list(raw)
        else ()
    )


def decode(row: JsonObject) -> DispatchWorktree | None:
    keys = ("dispatch_id", "repo", "worktree", "branch", "base_commit")
    did, repo, wt, br, base = (str_field(row, k) for k in keys)
    ts = row.get("created_at")
    if not (did and repo and wt and br and base):
        return None
    if isinstance(ts, bool) or not isinstance(ts, (int, float)):
        return None
    raw_paths = row.get("write_paths", [])
    raw_c = row.get("conflict_files")
    cfiles = tuple(x for x in raw_c if isinstance(x, str)) if is_list(raw_c) else ()
    return DispatchWorktree(
        did,
        str_field(row, "division"),
        repo,
        wt,
        br,
        base,
        str_field(row, "agent"),
        float(ts),
        _parse_status(str_field(row, "status")),
        cfiles,
        str_field(row, "brief_id"),
        str_field(row, "goal"),
        str_field(row, "scope"),
        str_field(row, "design"),
        parse_plan_links(row.get("plan_links")),
        tuple(str(p) for p in raw_paths) if is_list(raw_paths) else ("",),
    )

"""Data types, OID validation, and hold/record indexing for worktree auto-pruning."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from agent_ops import dispatch_worktree, merge_holds
    from agent_ops.jsontypes import JsonObject

type _DWT = dispatch_worktree.DispatchWorktree

_SUPERSEDED_BY_RE = re.compile(r"superseded\s+by\s+([A-Za-z0-9_.-]+)", re.IGNORECASE)
_HOLD_TIP_RE = re.compile(
    r"\b(?:superseded_)?tip=([0-9a-fA-F]{40}(?:[0-9a-fA-F]{24})?)\b"
)
_OID_RE = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")
DISPATCH_BRANCH = "dispatch/"


@dataclass(frozen=True)
class SupersessionProof:
    """Verified supersession binding one dispatch worktree to a merged replacement."""

    dispatch_id: str
    repo: Path
    worktree: Path
    branch: str
    tip: str
    superseded_at: float
    replacement_id: str
    hold_ids: frozenset[str] = frozenset()


@dataclass(frozen=True)
class AbandonmentProof:
    """Verified explicit abandonment record scoped to one dispatch worktree."""

    dispatch_id: str
    repo: Path
    worktree: Path
    branch: str
    tip: str
    abandoned_at: float
    created_at: float


@dataclass(frozen=True)
class CleanupProofs:
    """Blocking merge holds and verified supersession/abandonment proofs for a sweep."""

    held_keys: frozenset[str]
    superseded: Mapping[str, SupersessionProof]
    abandoned: Mapping[str, AbandonmentProof]


@dataclass(frozen=True)
class BoundRecord:
    """Validated dispatch-worktree metadata scoped to repo, worktree, branch, and time."""

    dispatch_id: str
    repo: Path
    worktree: Path
    branch: str
    created_at: float
    status: str


@dataclass(frozen=True)
class SupEdge:
    """One timestamped supersession link with optional repo and commit-tip binding."""

    target: str
    repo: Path | None
    tip: str
    ts: float
    hold_id: str = ""


@dataclass(frozen=True)
class AbandonRaw:
    """Parsed abandonment candidate awaiting record and age verification."""

    dispatch_id: str
    repo: Path
    worktree: Path | None
    branch: str
    tip: str
    abandoned_at: float


@dataclass(frozen=True)
class ScanData:
    """Structured supersession edges, repos, and abandonment candidates from disk."""

    repos: Mapping[str, Path]
    edges: Mapping[str, tuple[SupEdge, ...]]
    abandoned: tuple[AbandonRaw, ...]


def norm_oid(raw: str) -> str:
    """Normalize a 40- or 64-hex Git commit OID, or return empty string."""
    low = raw.strip().lower()
    return low if _OID_RE.fullmatch(low) else ""


def str_val(row: JsonObject, key: str) -> str:
    val = row.get(key)
    return val.strip() if isinstance(val, str) else ""


def finite_ts(val: object) -> float | None:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return None
    num = float(val)
    return num if math.isfinite(num) else None


def safe_resolve(raw: str) -> Path | None:
    try:
        return Path(raw).resolve() if raw else None
    except OSError:
        return None


def superseded_hold_info(hold: merge_holds.Hold) -> tuple[str, str, float] | None:
    """Extract ``(replacement_id, tip_oid, created_at)`` from a lead supersession hold."""
    match = (
        _SUPERSEDED_BY_RE.fullmatch(hold.reason.strip())
        if hold.authority == "lead"
        else None
    )
    rep = match.group(1) if match is not None else ""
    ts = finite_ts(hold.created) if rep and hold.source in {rep, "cli"} else None
    tip_m = _HOLD_TIP_RE.search(hold.detail) if ts is not None else None
    tip = norm_oid(tip_m.group(1)) if tip_m is not None else ""
    return (rep, tip, ts) if ts is not None and tip else None


def index_records(records: Sequence[_DWT]) -> dict[str, BoundRecord]:
    """Index valid dispatch-worktree records by dispatch ID."""
    out: dict[str, BoundRecord] = {}
    for rec in records:
        repo, wt, ts = (
            safe_resolve(rec.repo),
            safe_resolve(rec.worktree),
            finite_ts(rec.created_at),
        )
        if (
            rec.dispatch_id
            and repo is not None
            and wt is not None
            and ts is not None
            and rec.branch == f"{DISPATCH_BRANCH}{rec.dispatch_id}"
        ):
            out[rec.dispatch_id] = BoundRecord(
                rec.dispatch_id, repo, wt, rec.branch, ts, rec.status
            )
    return out

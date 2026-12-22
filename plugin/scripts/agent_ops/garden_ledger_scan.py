"""Garden ledger scan."""

from __future__ import annotations

import collections
from math import inf
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import (
    runs,
)
from agent_ops.commands import make_runner
from agent_ops.jsontypes import loads_object

if TYPE_CHECKING:
    from collections.abc import Iterator

    from agent_ops.jsontypes import JsonObject


_LEDGER_KINDS = frozenset({"stall", "blocked", "merge-failed", "collision"})

_LEDGER_RECOVERY = frozenset(
    {"claim", "takeover", "release", "progress", "unblock", "merged"}
)

_LIVE_STATUSES = frozenset({"running", "paused", "draining", "wrapping-up"})

_RECENT_REPO_WINDOW_S = 7 * 86400.0

_COMMON_DIR = ("rev-parse", "--path-format=absolute", "--git-common-dir")


def jsonl_objects(path: Path) -> Iterator[JsonObject]:
    if path.is_file():
        yield from filter(
            None, map(loads_object, path.read_text(encoding="utf-8").splitlines())
        )


def recent_runs(now: float) -> list[runs.Run]:
    cutoff = now - _RECENT_REPO_WINDOW_S
    return [
        r for r in runs.all_runs() if r.status in _LIVE_STATUSES or r.created >= cutoff
    ]


def _ledger_subject(entry: JsonObject, kind: str) -> tuple[str, ...]:
    if kind == "collision":
        return ("collision", str(entry.get("branch")), str(entry.get("other")))
    for field in ("unit", "session"):
        value = entry.get(field)
        if isinstance(value, str):
            return (field, value)
    return ()


def _ledger_counts(path: Path, now: float, cutoff: float) -> collections.Counter[str]:
    counts: collections.Counter[str] = collections.Counter()
    active: dict[tuple[str, ...], set[str]] = {}
    for entry in jsonl_objects(path):
        stamp, kind = entry.get("time"), entry.get("kind")
        if (
            isinstance(stamp, bool)
            or not isinstance(stamp, (int, float))
            or not -inf < stamp <= now
            or not isinstance(kind, str)
        ):
            continue
        kind = "blocked" if kind == "block" else kind
        subject = _ledger_subject(entry, kind)
        if kind in _LEDGER_RECOVERY or (
            kind == "collision" and entry.get("paths") == []
        ):
            _ = active.pop(subject, None)
        elif kind in _LEDGER_KINDS:
            incidents = active.setdefault(subject, set())
            if kind not in incidents and stamp >= cutoff:
                counts[kind] += 1
            incidents.add(kind)
    return counts


def scan_ledgers(now: float, cutoff: float) -> list[str]:
    """Summarize incident transitions in recent runs' shared Git ledgers."""
    items: list[str] = []
    git = make_runner("git", seconds=45.0)
    for run in recent_runs(now):
        if not run.units_repo:
            continue
        result = git(["-C", run.units_repo, *_COMMON_DIR])
        common = result.stdout.strip()
        if result.returncode != 0 or not common:
            continue
        ledger = Path(common) / "agent-ops" / run.id / "ledger.jsonl"
        counts = _ledger_counts(ledger, now, cutoff)
        if counts:
            summary = ", ".join(f"{k} x{v}" for k, v in counts.most_common())
            items.append(f"ledger ({run.title or run.id}): {summary}")
    return items

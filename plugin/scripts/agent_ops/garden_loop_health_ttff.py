"""Read-only TTFF p50/p90 detector for ``agent_ops.garden_loop_health``."""

from __future__ import annotations

import json
import math
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_ops import garden_loop_health_io as io

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping, Sequence
    from pathlib import Path


@dataclass(frozen=True)
class TtffSummary:
    """Time-to-first-actionable-failure distribution across dispatches."""

    sample_count: int
    p50_seconds: float | None
    p90_seconds: float | None
    min_seconds: float | None
    max_seconds: float | None


def _meta_start(path: Path) -> tuple[str, float] | None:
    try:
        parsed = json.loads(path.read_text(encoding="utf-8"))
        mtime = path.stat().st_mtime
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not io.is_obj(parsed) or not isinstance(did := parsed.get("dispatch_id"), str):
        return None
    if not did:
        return None
    return did, io.num(parsed.get("created_at")) or io.num(
        parsed.get("created")
    ) or mtime


def _dispatch_starts(root: Path, cutoff: float, moment: float) -> dict[str, float]:
    starts = {
        did: ts
        for row in io.load_json_array(root / "dispatch-worktrees.json")
        if isinstance(did := row.get("dispatch_id"), str)
        and did
        and (ts := io.num(row.get("created_at"))) is not None
        and cutoff <= ts <= moment
    }
    folder = root / "dispatches"
    for path in sorted(folder.glob("*.json")) if folder.is_dir() else ():
        if (item := _meta_start(path)) is None:
            continue
        did, ts = item
        if did not in starts and cutoff <= ts <= moment:
            starts[did] = ts
    return starts


def _is_failure_brief(row: Mapping[str, object]) -> bool:
    title, summary = row.get("title"), row.get("summary")
    if not isinstance(title, str) or not isinstance(summary, str):
        return False
    if title.startswith("Dispatched worker ended a turn"):
        return False
    if row.get("severity") == "blocker" or "conflict" in title.lower():
        return True
    return "gate: fail" in f"{title}\n{summary}".lower()


def _iter_briefs(root: Path) -> Iterator[dict[str, object]]:
    bdir, adir = root / "briefs", root / "archive" / "briefs"
    for path in sorted(bdir.glob("*.json")) if bdir.is_dir() else ():
        yield from io.load_json_array(path)
    for path in sorted(adir.glob("*.jsonl")) if adir.is_dir() else ():
        yield from io.iter_jsonl(path)


def _pct(vals: Sequence[float], q: float) -> float:
    pos = (len(vals) - 1) * q
    lo, hi = math.floor(pos), math.ceil(pos)
    return vals[lo] + (vals[hi] - vals[lo]) * (pos - lo)


def compute_ttff(
    *,
    state_dir: Path | None = None,
    now: float | None = None,
    window_days: int = io.DEFAULT_WINDOW_DAYS,
) -> TtffSummary:
    """Compute TTFF p50/p90 from dispatch creation to first failure brief."""
    moment = time.time() if now is None else now
    root = io.resolve_state_dir(state_dir)
    starts = _dispatch_starts(root, moment - window_days * 86400.0, moment)
    earliest: dict[str, float] = {}
    for brief in _iter_briefs(root):
        run_id, ts = brief.get("run_id"), io.num(brief.get("created"))
        if not (isinstance(run_id, str) and run_id in starts and ts is not None):
            continue
        if starts[run_id] <= ts <= moment and _is_failure_brief(brief):
            earliest[run_id] = min(earliest.get(run_id, ts), ts)
    samples = sorted(earliest[did] - starts[did] for did in earliest)
    if not samples:
        return TtffSummary(0, None, None, None, None)
    return TtffSummary(
        len(samples), _pct(samples, 0.5), _pct(samples, 0.9), samples[0], samples[-1]
    )

"""Per-division ``max_pending_review`` backpressure config and verdicts."""

from __future__ import annotations

import os
import time
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import review_backpressure_io as io

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping

DEFAULT_MAX_PENDING_REVIEW = 5
_REV_SEV = frozenset({"decision", "blocker"})
_UNMERGED = frozenset({"active", "conflict"})
type _Ctx = tuple[set[str], set[str], set[str], set[str], float]


def _non_neg_int(raw: object) -> int | None:
    return raw if type(raw) is int and raw >= 0 else None


@dataclass(frozen=True)
class BackpressureConfig:
    default_limit: int = DEFAULT_MAX_PENDING_REVIEW
    division_limits: Mapping[str, int] = field(default_factory=dict[str, int])

    def limit_for(self, division: str) -> int:
        return self.division_limits.get(division, self.default_limit)


@dataclass(frozen=True)
class PendingReviewCounts:
    done_unmerged: int = 0
    in_flight: int = 0
    open_review_briefs: int = 0

    @property
    def total(self) -> int:
        return self.done_unmerged + self.in_flight + self.open_review_briefs


@dataclass(frozen=True)
class BackpressureVerdict:
    division: str
    admitted: bool
    limit: int
    counts: PendingReviewCounts

    def reason(self) -> str:
        if self.limit == 0:
            return f"review backpressure disabled for {self.division}"
        c, st = self.counts, "ok for" if self.admitted else "held"
        return f"review backpressure {st} {self.division}: {c.total}/{self.limit} pending (done_unmerged={c.done_unmerged}, in_flight={c.in_flight}, open_briefs={c.open_review_briefs})"


def _config_path(path: Path | None) -> Path:
    root = os.environ.get("XDG_CONFIG_HOME", "").strip()
    base = Path(root).expanduser() if root else Path.home() / ".config"
    return path or base / "agent-ops/config.toml"


def _division_overrides(sec: Mapping[str, object]) -> dict[str, int]:
    nested = sec.get("divisions")
    pairs: list[tuple[str, object]] = list(nested.items()) if io.is_dict(nested) else []
    for k, sub in sec.items():
        if k not in {"max_pending_review", "divisions"} and io.is_dict(sub):
            pairs.append((k, sub.get("max_pending_review")))
    out: dict[str, int] = {}
    for d, v in pairs:
        if (name := d.strip()) and (n := _non_neg_int(v)) is not None:
            out[name] = n
    return out


def load_config(path: Path | None = None) -> BackpressureConfig:
    """Parse ``[backpressure]`` settings from ``config.toml``."""
    try:
        parsed = tomllib.loads(_config_path(path).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
        return BackpressureConfig()
    if not io.is_dict(sec := parsed.get("backpressure")):
        return BackpressureConfig()
    val = _non_neg_int(sec.get("max_pending_review"))
    default = DEFAULT_MAX_PENDING_REVIEW if val is None else val
    return BackpressureConfig(default, _division_overrides(sec))


def _is_manual(row: Mapping[str, object]) -> bool:
    rid, summary = io.txt(row, "run_id"), row.get("summary")
    hb = f"Worker {rid} ended a turn without filing a manual brief. Completion is unconfirmed."
    pfx = f"Worker {rid} stopped without filing a manual brief;"
    ok = isinstance(summary, str) and not summary.startswith(pfx)
    return all((rid, ok, summary != hb))


def _open_brief(
    row: Mapping[str, object], excluded: set[str], closed: set[str], now: float
) -> bool:
    a, b = row.get("resolved") is not None, row.get("severity") not in _REV_SEV
    c, d = row.get("status") in io.TERM, bool(row.get("superseded_by"))
    bad = (a, b, c, d, io.txt(row, "id") in closed, io.txt(row, "run_id") in excluded)
    ts = io.num(row.get("created"))
    return not any(bad) and ts is not None and now - ts <= io.DAY_S


def _classify_wt(row: Mapping[str, object], root: Path, ctx: _Ctx) -> tuple[str, bool]:
    reported, holds, sup, live, now = ctx
    did, br = io.txt(row, "dispatch_id"), io.txt(row, "branch")
    st = row.get("status", "active")
    if any(({did, br} & sup, io.dispatch_closed(root, did))):
        return "", True
    gstate = io.git_state(row)
    if gstate == "missing":
        return "", True
    if st not in _UNMERGED:
        return "", st != "failed"
    ts = io.num(row.get("created_at"))
    age = now - ts if ts is not None else io.DAY_S + 1.0
    is_done = any((st == "conflict", did in reported))
    if all((is_done, gstate != "unmerged")):
        return "", gstate == "merged"
    d_opt, f_opt = (holds, io.DAY_S, "done"), (live, io.FLIGHT_S, "in_flight")
    keep, ttl, label = d_opt if is_done else f_opt
    keys = {did, br if is_done else io.txt(row, "agent")}
    return (label, True) if any((keys & keep, age <= ttl)) else ("", False)


def count_pending_review(
    division: str,
    *,
    state_dir: Path | None = None,
    now: float | None = None,
    live_agents: Collection[str] | None = None,
) -> PendingReviewCounts:
    """Count live done-unmerged worktrees, in-flight builds, and open review briefs."""
    moment = time.time() if now is None else now
    data = io.load_io(division, state_dir, live_agents)
    root, briefs, wts, holds, sup, closed, live = data
    reported = {io.txt(r, "run_id") for r in filter(_is_manual, briefs)}
    ctx = (reported, holds, sup, live, moment)
    done, in_flight, excluded = 0, 0, set(sup)
    for row in wts:
        if not (did := io.txt(row, "dispatch_id")):
            continue
        kind, skip = _classify_wt(row, root, ctx)
        if skip:
            excluded.add(did)
        done += kind == "done"
        in_flight += kind == "in_flight"
    open_b = sum(_open_brief(r, excluded, closed, moment) for r in briefs)
    return PendingReviewCounts(done, in_flight, open_b)


def check_backpressure(
    division: str,
    *,
    config_path: Path | None = None,
    state_dir: Path | None = None,
    config: BackpressureConfig | None = None,
    now: float | None = None,
) -> BackpressureVerdict:
    """Evaluate whether ``division`` is under its ``max_pending_review`` cap."""
    cfg = load_config(config_path) if config is None else config
    lim = cfg.limit_for(division)
    cnt = count_pending_review(division, state_dir=state_dir, now=now)
    return BackpressureVerdict(division, any((lim == 0, cnt.total < lim)), lim, cnt)

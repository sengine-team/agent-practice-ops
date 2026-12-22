"""Per-division ``max_pending_review`` backpressure config and verdicts."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_ops import review_backpressure_io as io

if TYPE_CHECKING:
    from collections.abc import Collection
    from pathlib import Path

from agent_ops.review_grants import (
    DEFAULT_MAX_PENDING_REVIEW as DEFAULT_MAX_PENDING_REVIEW,
)
from agent_ops.review_grants import BackpressureConfig as BackpressureConfig
from agent_ops.review_grants import brief_runs as _brief_runs
from agent_ops.review_grants import grants as _grants
from agent_ops.review_grants import load_config as load_config

_NP = ("audit:", "info:", "[audit]", "[info]")
type _Ctx = tuple[io.S, io.S, io.S, io.S, io.S, float]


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
        c, st = self.counts, ("held", "ok for")[self.admitted]
        return f"review backpressure {st} {self.division}: {c.total}/{self.limit} pending (done_unmerged={c.done_unmerged}, in_flight={c.in_flight}, open_briefs={c.open_review_briefs})"


def _open_brief(r: io.Row, ex: io.S, st: io.S, cl: io.S, now: float) -> bool:
    t, g, rid, bid = io.txt, r.get, io.txt(r, "run_id"), io.txt(r, "id")
    if (ts := io.num(g("created"))) is None:
        return False
    a = any((g("resolved") is not None, g("superseded_by"), bid in cl, rid in ex))
    b = any((g("severity") not in {"decision", "blocker"}, g("status") in io.TERM))
    c = any((g("kind") in {"info", "audit"}, t(r, "title").lower().startswith(_NP)))
    return all((not any((a, b, c)), now - ts <= (io.DONE, io.DAY)[rid not in st]))


def _classify_wt(row: io.Row, root: Path, ctx: _Ctx) -> tuple[str, str]:
    rep, fail, holds, sup, live, now = ctx
    did, br = io.txt(row, "dispatch_id"), io.txt(row, "branch")
    st = row.get("status", "active")
    if st not in ("active", "conflict", "failed"):
        return "", "all"
    gs = io.git_state(row)
    g1 = any(({did, br} & sup, row.get("superseded_by"), gs == "missing"))
    if g1 or io.dispatch_closed(root, did):
        return "", "all"
    age = 9e4 if (ts := io.num(row.get("created_at"))) is None else now - ts
    stale = ("", "stale")[all((age > io.DONE, not ({did, br} & holds)))]
    if st not in {"active", "conflict"}:
        return "", ("all", stale)[st == "failed"]
    is_done = any((st == "conflict", did in rep))
    if any((all((did in fail, st != "conflict")), all((is_done, gs != "unmerged")))):
        return "", (stale, "all")[gs == "merged"]
    k, lim, lb = ((live, io.FLY, "in_flight"), (holds, io.DONE, "done"))[is_done]
    keys = {did, (io.txt(row, "agent"), br)[is_done]}
    return (("", "stale"), (lb, "all"))[any((keys & k, age <= lim))]


def count_pending_review(
    division: str,
    *,
    state_dir: Path | None = None,
    now: float | None = None,
    live_agents: Collection[str] | None = None,
    config_path: Path | None = None,
) -> PendingReviewCounts:
    """Count live done-unmerged worktrees, in-flight builds, and open review briefs."""
    t, div = time.time() if now is None else now, division
    data = io.load_io(div, state_dir, live_agents, config_path)
    return _count(div, t, data)


def review_snapshot(
    names: Collection[str], root: Path, now: float, agents: Collection[str]
) -> dict[str, PendingReviewCounts]:
    """Share one read of the review ledgers across the startup report."""
    if not names:
        return {}
    d, active, all_rows, wts, sa, holds, sup, closed, live, _ = io.load_io(
        "", root, agents, None
    )
    index = {io.txt(row, "id"): row for row in all_rows}

    def partition(rows: io.Rows, field: str = "division") -> dict[str, io.Rows]:
        groups: dict[str, io.Rows] = {}
        for row in rows:
            key = io.txt(row, field) if field == "overseer" else row.get(field)
            if isinstance(key, str):
                groups.setdefault(key, []).append(row)
        return groups

    current = partition(active)
    history = partition(all_rows)
    work = partition(wts)
    approvals = partition(sa, "overseer")
    config = io.read_toml(None)
    return {
        name: _count(
            name,
            now,
            (
                d,
                current.get(name, []),
                history.get(name, []),
                work.get(name, []),
                approvals.get(name, []),
                holds,
                sup,
                closed,
                live,
                io.delegations(config, name),
            ),
            index,
        )
        for name in names
    }


def _count(
    div: str, t: float, data: io.IoData, index: io.Map | None = None
) -> PendingReviewCounts:
    root, active, all_rows, wts, sa, holds, sup, cl, live, rm = data
    ab = index if index is not None else {io.txt(r, "id"): r for r in all_rows}
    all_div = [r for r in all_rows if r.get("division") == div]
    decs = {io.txt(r, "id") for r in all_div if r.get("severity") == "decision"}
    cl = cl | _grants(sa, div, ab, decs - {""}, rm)
    ctx = (*_brief_runs(all_div), holds, sup, live, t)
    done, fly, ex, stale = 0, 0, set(sup), set[str]()
    for row in wts:
        if all((row.get("division") == div, did := io.txt(row, "dispatch_id"))):
            kind, tag = _classify_wt(row, root, ctx)
            {"all": ex, "stale": stale}.get(tag, set[str]()).add(did)
            done, fly = done + (kind == "done"), fly + (kind == "in_flight")
    op = (_open_brief(r, ex, stale, cl, t) for r in active if r.get("division") == div)
    return PendingReviewCounts(done, fly, sum(op))


def check_backpressure(
    division: str,
    *,
    config_path: Path | None = None,
    state_dir: Path | None = None,
    config: BackpressureConfig | None = None,
    now: float | None = None,
) -> BackpressureVerdict:
    """Evaluate whether ``division`` is under its ``max_pending_review`` cap."""
    lim = (load_config(config_path) if config is None else config).limit_for(division)
    fn = count_pending_review
    cnt = fn(division, state_dir=state_dir, now=now, config_path=config_path)
    return BackpressureVerdict(division, any((lim == 0, cnt.total < lim)), lim, cnt)

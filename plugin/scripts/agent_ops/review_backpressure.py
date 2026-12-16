"""Per-division ``max_pending_review`` backpressure config and verdicts."""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import review_backpressure_io as io

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping

DEFAULT_MAX_PENDING_REVIEW = 5
_NP = ("audit:", "info:", "[audit]", "[info]")
_BID_RE = re.compile(r"\bb-[0-9a-zA-Z]+(?:-[0-9a-zA-Z]+)*\b")
_EXT = "external-dep beats-custom=true license=compatible health=ok spend=0"
type _Ctx = tuple[io.S, io.S, io.S, io.S, io.S, float]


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
        c, st = self.counts, ("held", "ok for")[self.admitted]
        return f"review backpressure {st} {self.division}: {c.total}/{self.limit} pending (done_unmerged={c.done_unmerged}, in_flight={c.in_flight}, open_briefs={c.open_review_briefs})"


def load_config(path: Path | None = None) -> BackpressureConfig:
    """Parse ``[backpressure]`` settings from ``config.toml``."""
    if not io.is_dict(sec := io.read_toml(path).get("backpressure")):
        return BackpressureConfig()
    m, ok = "max_pending_review", io.is_dict
    ps = list(n.items()) if ok(n := sec.get("divisions")) else []
    ps += [(k, v.get(m)) for k, v in (sec | {"divisions": None}).items() if ok(v)]
    lim = v if type(v := sec.get(m)) is int and v >= 0 else DEFAULT_MAX_PENDING_REVIEW
    divs = {n: x for d, x in ps if type(x) is int and all((n := d.strip(), x >= 0))}
    return BackpressureConfig(lim, divs)


def _brief_runs(briefs: io.Rows) -> tuple[io.S, io.S]:
    rep, ft, pt = set[str](), dict[str, float](), dict[str, float]()
    for r in briefs:
        rid, s = io.txt(r, "run_id"), r.get("summary")
        hb = f"Worker {rid} ended a turn without filing a manual brief. Completion is unconfirmed."
        pfx = f"Worker {rid} stopped without filing a manual brief;"
        if not (isinstance(s, str) and all((rid, not s.startswith(pfx), s != hb))):
            continue
        rep.add(rid)
        ts, body = io.num(r.get("created")) or 0.0, f"{io.txt(r, 'title')}\n{s}".lower()
        if any(("gate: fail" in body, r.get("status") == "failed")):
            ft[rid] = max(ft.get(rid, -1.0), ts)
        elif all((r.get("severity") == "info", "gate: pass" in body)):
            pt[rid] = max(pt.get(rid, -1.0), ts)
    return rep, {k for k, t in ft.items() if t >= pt.get(k, -1.0)}


def _sup(r: io.Row | None, repo: str, sc: str, sev: str, kind: str = "") -> bool:
    if r is None:
        return False
    ls = io.txt(r, "summary").splitlines()
    ext = any((kind != "external-dep", _EXT in ls))
    return all((r.get("severity") == sev, io.txt(r, "repo") == repo, sc in ls, ext))


def _grants(sa: io.Rows, div: str, ab: io.Map, decs: io.S, rm: set[io.Rec]) -> io.S:
    out, t = set[str](), io.txt
    for r in sa:
        rp, kd, tg = t(r, "repo"), t(r, "kind"), t(r, "target")
        did, dl, eid = t(r, "decision"), t(r, "delegation"), t(r, "expert_opinion")
        ks = {(kd, dl, "", ""), (kd, dl, "", rp), (kd, dl, tg, rp)}
        a = all((r.get("verdict") == "approve", t(r, "overseer") == div, rp, tg))
        if not all((a, ks & rm, did in decs, dl in ab)):
            continue
        sc, dec = f"{kd}:{tg}", ab[did]
        if all((_sup(dec, rp, sc, "decision"), _sup(ab.get(eid), rp, sc, "info", kd))):
            refs = set(_BID_RE.findall(f"{t(dec, 'title')}\n{t(dec, 'summary')}"))
            out.add(did)
            for x in (refs & decs) - {dl}:
                s = f"{t(ab[x], 'title')} {t(ab[x], 'summary')}".lower()
                if all((Path(t(ab[x], "repo")).name == Path(rp).name, "sprawl" in s)):
                    out.add(x)
    return out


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
    st, gs = row.get("status", "active"), io.git_state(row)
    g1 = any(({did, br} & sup, row.get("superseded_by"), gs == "missing"))
    if any((g1, io.dispatch_closed(root, did))):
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
    root, active, all_rows, wts, sa, holds, sup, cl, live, rm = data
    ab, all_div, decs = dict[str, io.Row](), list[io.Row](), set[str]()
    for r in all_rows:
        ab[bid := io.txt(r, "id")] = r
        if r.get("division") == div:
            all_div.append(r)
            if r.get("severity") == "decision":
                decs.add(bid)
    cl |= _grants(sa, div, ab, decs - {""}, rm)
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

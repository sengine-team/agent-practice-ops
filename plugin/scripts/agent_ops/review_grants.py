"""Review grants."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import review_backpressure_io as io

if TYPE_CHECKING:
    from collections.abc import Mapping


DEFAULT_MAX_PENDING_REVIEW = 0

_BID_RE = re.compile(r"\bb-[0-9a-zA-Z]+(?:-[0-9a-zA-Z]+)*\b")

_EXT = "external-dep beats-custom=true license=compatible health=ok spend=0"


@dataclass(frozen=True)
class BackpressureConfig:
    default_limit: int = DEFAULT_MAX_PENDING_REVIEW
    division_limits: Mapping[str, int] = field(default_factory=dict[str, int])

    def limit_for(self, division: str) -> int:
        return self.division_limits.get(division, self.default_limit)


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


def brief_runs(briefs: io.Rows) -> tuple[io.S, io.S]:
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


def _linked_grants(dec: io.Row, ab: io.Map, decs: io.S, rp: str) -> io.S:
    t = io.txt
    out = set[str]()
    refs = set(_BID_RE.findall(f"{t(dec, 'title')}\n{t(dec, 'summary')}"))
    for x in refs & decs:
        s = f"{t(ab[x], 'title')} {t(ab[x], 'summary')}".lower()
        if all((Path(t(ab[x], "repo")).name == Path(rp).name, "sprawl" in s)):
            out.add(x)
    return out


def grants(sa: io.Rows, div: str, ab: io.Map, decs: io.S, rm: set[io.Rec]) -> io.S:
    out, t = set[str](), io.txt
    for r in sa:
        rp, kd, tg = t(r, "repo"), t(r, "kind"), t(r, "target")
        did, dl, eid = t(r, "decision"), t(r, "delegation"), t(r, "expert_opinion")
        ks = {(kd, dl, "", ""), (kd, dl, "", rp), (kd, dl, tg, rp)}
        a = all((r.get("verdict") == "approve", t(r, "overseer") == div, rp, tg))
        if not all((a, ks & rm, did in decs, dl in ab)):
            continue
        sc, dec = f"{kd}:{tg}", ab[did]
        if kd == "exact":
            from agent_ops.sprawl_exact import checked_line

            sc, issue = checked_line(r, Path(rp), t(dec, "summary"))
            if issue or t(ab.get(eid, {}), "division") != div:
                continue
        if all((_sup(dec, rp, sc, "decision"), _sup(ab.get(eid), rp, sc, "info", kd))):
            out.add(did)
            out.update(_linked_grants(dec, ab, decs - {dl}, rp))
    return out

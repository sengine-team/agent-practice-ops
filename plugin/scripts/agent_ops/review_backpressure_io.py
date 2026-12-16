"""State-file readers for ``agent_ops.review_backpressure``."""

from __future__ import annotations

import json
import os
import tomllib
from itertools import chain
from pathlib import Path
from typing import TYPE_CHECKING, TypeGuard

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping

type Row = dict[str, object]
type Rows = list[Row]
type Map = dict[str, Row]
type S = set[str]
type Rec = tuple[str, str, str, str]
type Ag = Collection[str] | None
type IoData = tuple[Path, Rows, Rows, Rows, Rows, S, S, S, S, set[Rec]]

_T1 = {"merged", "failed", "reaped", "returned", "closed", "fulfilled"}
TERM = frozenset(_T1 | {"abandoned", "superseded", "cancelled", "resolved"})
_K1 = {"plan-budget", "redesign", "limit-weakening", "edge"}
_KINDS = frozenset(_K1 | {"new-module", "capability", "accepted-cap", "external-dep"})
DAY, DONE, FLY = 86_400.0, 21_600.0, 14_400.0


def is_dict(v: object) -> TypeGuard[Row]:
    return isinstance(v, dict)


def is_list(v: object) -> TypeGuard[list[object]]:
    return isinstance(v, list)


def num(v: object) -> float | None:
    return float(v) if isinstance(v, int | float) and not isinstance(v, bool) else None


def txt(row: Mapping[str, object], key: str) -> str:
    return v.strip() if isinstance(v := row.get(key), str) else ""


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="ignore").strip()
    except OSError:
        return ""


def read_toml(path: Path | None) -> Row:
    x = os.environ.get("XDG_CONFIG_HOME", "").strip()
    p = path or Path(x or "~/.config").expanduser() / "agent-ops/config.toml"
    try:
        return tomllib.loads(_read_text(p))
    except tomllib.TOMLDecodeError:
        return {}


def _state_path(d: Path | None) -> Path:
    s = os.environ.get("AGENT_OPS_STATE_DIR", "").strip()
    x = os.environ.get("XDG_STATE_HOME", "").strip() or "~/.local/state"
    return d or (Path(s) if s else Path(x) / "agent-ops").expanduser()


def _loads(text: str) -> Rows:
    try:
        r: object = json.loads(text)
    except json.JSONDecodeError:
        return []
    return list(filter(is_dict, r if is_list(r) else [r]))


def _rows(path: Path) -> Rows:
    body = _read_text(path)
    ps = body.splitlines() if path.suffix == ".jsonl" else (body,)
    return list(chain.from_iterable(map(_loads, filter(str.strip, ps))))


def _ref_sha(gd: Path, ref: str) -> str:
    if sha := _read_text(gd / ref):
        return sha
    ps = map(str.split, _read_text(gd / "packed-refs").splitlines())
    return {p[1]: p[0] for p in ps if len(p) >= 2}.get(ref, "")


def git_state(row: Mapping[str, object]) -> str:
    wt, repo = txt(row, "worktree"), txt(row, "repo")
    if not wt or not Path(wt).is_dir():
        return "missing"
    if not repo or not (gd := Path(repo) / ".git").is_dir():
        return "unmerged"
    if not (br := _ref_sha(gd, f"refs/heads/{txt(row, 'branch')}")):
        return "missing"
    head = _read_text(gd / "HEAD")
    tip = _ref_sha(gd, head[5:].strip()) if head.startswith("ref:") else head
    bs = ("uncommitted", "unmerged")[row.get("status") == "conflict"]
    return {tip: "merged", txt(row, "base_commit"): bs}.get(br, "unmerged")


def dispatch_closed(root: Path, did: str) -> bool:
    rs = _rows(root / "dispatches" / f"{did}.json")
    cs = (any((r.get("status") in TERM, r.get("superseded_by"))) for r in rs)
    return any((*cs, *(r.get("agent_kind") == "failed" for r in rs)))


def _remit(cfg: Path | None, div: str) -> set[Rec]:
    raw, out = read_toml(cfg).get("sprawl_delegations"), set[Rec]()
    for it in filter(is_dict, raw if is_list(raw) else ()):
        ks, ev = it.get("kinds"), txt(it, "evidence")
        rp, t = txt(it, "repo"), txt(it, "target")
        ok = all((it.get("division") == div, ev, any(("repo" not in it, rp))))
        if all((ok, any(("target" not in it, all((t, rp)))))) and is_list(ks):
            out |= {(k, ev, t, rp) for k in _KINDS if k in ks}
    return out


def load_io(div: str, st: Path | None, ag: Ag, cfg: Path | None) -> IoData:
    d, ch = _state_path(st), chain.from_iterable
    act = list(ch(map(_rows, sorted((d / "briefs").glob("*.json")))))
    arch = list(ch(map(_rows, sorted((d / "archive/briefs").glob("*.jsonl")))))
    wts, sa = _rows(d / "dispatch-worktrees.json"), _rows(d / "sprawl-approvals.json")
    holds, sup, cl = set[str](), set[str](), set[str]()
    for r in _rows(d / "merge-holds.json"):
        if all((r.get("released") is None, k := txt(r, "key"))):
            (holds, sup)["superseded" in txt(r, "reason").lower()].add(k)
    for r in _rows(d / "decisions.json") + _rows(d / "archive/decisions.jsonl"):
        a = any((r.get("cleared") is not None, r.get("status") in TERM))
        if any((a, r.get("answer"), r.get("local_disposition"))):
            cl.add(txt(r, "id"))
    live = {txt(r, "dispatch_id") for r in _rows(d / "stop-held.json")}
    live = (live | set(map(str.strip, ag or ()))) - {""}
    return d, act, arch + act, wts, sa, holds, sup, cl - {""}, live, _remit(cfg, div)

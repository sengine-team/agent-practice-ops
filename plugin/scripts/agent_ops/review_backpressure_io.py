"""State-file readers for ``agent_ops.review_backpressure``."""

from __future__ import annotations

import json
import subprocess
from itertools import chain
from pathlib import Path
from typing import TYPE_CHECKING, TypeGuard

from agent_ops.review_archive import ArchiveCache

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping

from agent_ops.review_state_reader import Row as Row
from agent_ops.review_state_reader import is_list as is_list
from agent_ops.review_state_reader import num as num
from agent_ops.review_state_reader import read_state_text as _read_text
from agent_ops.review_state_reader import read_toml as read_toml
from agent_ops.review_state_reader import state_path as _state_path
from agent_ops.review_state_reader import txt as txt

type Rows = list[Row]
type Map = dict[str, Row]
type S = set[str]
type Rec = tuple[str, str, str, str]
type Ag = Collection[str] | None
type IoData = tuple[Path, Rows, Rows, Rows, Rows, S, S, S, S, set[Rec]]

_T1 = {"merged", "failed", "reaped", "returned", "closed", "fulfilled"}
TERM = frozenset(_T1 | {"abandoned", "superseded", "cancelled", "resolved"})
_K1 = {"exact", "plan-budget", "redesign", "limit-weakening", "edge"}
_KINDS = frozenset(_K1 | {"new-module", "capability", "accepted-cap", "external-dep"})
DAY, DONE, FLY = 86_400.0, 21_600.0, 14_400.0


def is_dict(v: object) -> TypeGuard[Row]:
    return isinstance(v, dict)


def _loads(text: str) -> Rows:
    try:
        r: object = json.loads(text)
    except json.JSONDecodeError:
        return []
    return list(filter(is_dict, r if is_list(r) else [r]))


def _rows(path: Path) -> Rows:
    return _parse_rows(_read_text(path), path)


def _parse_rows(body: str, path: Path) -> Rows:
    ps = body.splitlines() if path.suffix == ".jsonl" else (body,)
    return list(chain.from_iterable(map(_loads, filter(str.strip, ps))))


_BRIEF_FIELDS = frozenset(
    {
        "id",
        "division",
        "run_id",
        "summary",
        "created",
        "title",
        "severity",
        "status",
        "repo",
    }
)


def _read_archive(path: Path) -> Rows | None:
    try:
        body = path.read_text(encoding="utf-8", errors="ignore").strip()
    except OSError:
        return None
    return _parse_rows(body, path)


def _archived_briefs(path: Path) -> tuple[Row, ...] | None:
    """Keep only historical fields that can change review classification."""
    rows = _read_archive(path)
    if rows is None:
        return None
    return tuple(
        {key: value for key, value in row.items() if key in _BRIEF_FIELDS}
        for row in rows
    )


def _archived_closed(path: Path) -> tuple[str, ...] | None:
    """Reduce archived decisions to the closeout IDs the review counter consumes."""
    rows = _read_archive(path)
    if rows is None:
        return None
    return tuple(
        ident
        for row in rows
        if any(
            (
                row.get("cleared") is not None,
                row.get("status") in TERM,
                row.get("answer"),
                row.get("local_disposition"),
            )
        )
        if (ident := txt(row, "id"))
    )


_ARCHIVED_BRIEFS: ArchiveCache[Row] = ArchiveCache(_archived_briefs)
_ARCHIVED_CLOSED: ArchiveCache[str] = ArchiveCache(_archived_closed)


def _ref_sha(gd: Path, ref: str) -> str:
    if sha := _read_text(gd / ref):
        return sha
    ps = map(str.split, _read_text(gd / "packed-refs").splitlines())
    return {p[1]: p[0] for p in ps if len(p) >= 2}.get(ref, "")


def git_state(row: Mapping[str, object]) -> str:
    wt, repo = txt(row, "worktree"), txt(row, "repo")
    if not all((wt, Path(wt).is_dir())):
        return "missing"
    gd = Path(repo) / ".git"
    if not all((repo, gd.is_dir())):
        return "unmerged"
    if not (br := _ref_sha(gd, f"refs/heads/{txt(row, 'branch')}")):
        return "missing"
    head = _read_text(gd / "HEAD")
    tip = _ref_sha(gd, head[5:].strip()) if head.startswith("ref:") else head
    bs = ("uncommitted", "unmerged")[row.get("status") == "conflict"]
    if state := {tip: "merged", txt(row, "base_commit"): bs}.get(br, ""):
        return state
    try:
        cmd = ["git", "-C", repo, "merge-base", "--is-ancestor", br, tip]
        res = subprocess.run(cmd, capture_output=True, check=False, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return "unmerged"
    return ("unmerged", "merged")[res.returncode == 0]


def dispatch_closed(root: Path, did: str) -> bool:
    rs = _rows(root / "dispatches" / f"{did}.json")
    cs = (any((r.get("status") in TERM, r.get("superseded_by"))) for r in rs)
    return any((*cs, *(r.get("agent_kind") == "failed" for r in rs)))


def remit(cfg: Path | None, div: str) -> set[Rec]:
    return delegations(read_toml(cfg), div)


def delegations(config: Row, div: str) -> set[Rec]:
    raw, out = config.get("sprawl_delegations"), set[Rec]()
    for it in filter(is_dict, raw if is_list(raw) else ()):
        ks, ev = it.get("kinds"), txt(it, "evidence")
        rp, t = txt(it, "repo"), txt(it, "target")
        ok = all((it.get("division") == div, ev, any(("repo" not in it, rp))))
        if all((ok, any(("target" not in it, all((t, rp)))))) and is_list(ks):
            out |= {(k, ev, t, rp) for k in _KINDS if k in ks and (k != "exact" or rp)}
    return out


def load_io(div: str, st: Path | None, ag: Ag, cfg: Path | None) -> IoData:
    d, ch = _state_path(st), chain.from_iterable
    act = list(ch(map(_rows, sorted((d / "briefs").glob("*.json")))))
    arch = list(
        ch(map(_ARCHIVED_BRIEFS.rows, sorted((d / "archive/briefs").glob("*.jsonl"))))
    )
    wts, sa = _rows(d / "dispatch-worktrees.json"), _rows(d / "sprawl-approvals.json")
    holds, sup, cl = set[str](), set[str](), set[str]()
    for r in _rows(d / "merge-holds.json"):
        if all((r.get("released") is None, k := txt(r, "key"))):
            (holds, sup)["superseded" in txt(r, "reason").lower()].add(k)
    for r in _rows(d / "decisions.json"):
        a = any((r.get("cleared") is not None, r.get("status") in TERM))
        if any((a, r.get("answer"), r.get("local_disposition"))):
            cl.add(txt(r, "id"))
    cl.update(_ARCHIVED_CLOSED.rows(d / "archive/decisions.jsonl"))
    live = {txt(r, "dispatch_id") for r in _rows(d / "stop-held.json")}
    live = (live | set(map(str.strip, ag or ()))) - {""}
    return d, act, arch + act, wts, sa, holds, sup, cl - {""}, live, remit(cfg, div)

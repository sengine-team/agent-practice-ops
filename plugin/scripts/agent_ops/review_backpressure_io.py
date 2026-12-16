"""State-file readers for ``agent_ops.review_backpressure``."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import TYPE_CHECKING, TypeGuard

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping

type Rows = list[dict[str, object]]
type IoData = tuple[Path, Rows, Rows, set[str], set[str], set[str], set[str]]

_TERM_A = {"merged", "failed", "reaped", "returned", "closed"}
TERM = frozenset(_TERM_A | {"abandoned", "superseded", "cancelled", "resolved"})
DAY_S, FLIGHT_S = 86_400.0, 14_400.0


def is_dict(raw: object) -> TypeGuard[dict[str, object]]:
    return isinstance(raw, dict)


def _is_list(raw: object) -> TypeGuard[list[object]]:
    return isinstance(raw, list)


def num(raw: object) -> float | None:
    if isinstance(raw, int | float) and not isinstance(raw, bool):
        return float(raw)
    return None


def txt(row: Mapping[str, object], key: str) -> str:
    val = row.get(key)
    return val.strip() if isinstance(val, str) else ""


def _state_path(state_dir: Path | None) -> Path:
    if state_dir is not None:
        return state_dir
    if direct := os.environ.get("AGENT_OPS_STATE_DIR", "").strip():
        return Path(direct).expanduser()
    xdg = os.environ.get("XDG_STATE_HOME", "").strip()
    base = Path(xdg).expanduser() if xdg else Path.home() / ".local/state"
    return base / "agent-ops"


def _read_rows(path: Path) -> Rows:
    try:
        body = path.read_text(encoding="utf-8")
        if path.suffix == ".jsonl":
            body = f"[{','.join(filter(str.strip, body.splitlines()))}]"
        raw = json.loads(body)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return []
    rows = [raw] if is_dict(raw) else raw if _is_list(raw) else []
    return list(filter(is_dict, rows))


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="ignore").strip()
    except OSError:
        return ""


def _ref_sha(gd: Path, ref: str) -> str:
    if sha := _read_text(gd / ref):
        return sha
    lines = _read_text(gd / "packed-refs").splitlines()
    return {p[1]: p[0] for ln in lines if len(p := ln.split()) >= 2}.get(ref, "")


def git_state(row: Mapping[str, object]) -> str:
    wt, repo = txt(row, "worktree"), txt(row, "repo")
    if not all((wt, Path(wt).is_dir())):
        return "missing"
    gd = Path(repo) / ".git"
    if not all((repo, gd.is_dir())):
        return "unmerged"
    br_sha = _ref_sha(gd, f"refs/heads/{txt(row, 'branch')}")
    if not br_sha:
        return "missing"
    head = _read_text(gd / "HEAD")
    h_sha = _ref_sha(gd, head[5:].strip()) if head.startswith("ref:") else head
    if br_sha == txt(row, "base_commit"):
        return "unmerged" if row.get("status") == "conflict" else "uncommitted"
    return "merged" if br_sha == h_sha else "unmerged"


def dispatch_closed(root: Path, did: str) -> bool:
    rows = _read_rows(root / "dispatches" / f"{did}.json")
    return any(any((r.get("status") in TERM, r.get("superseded_by"))) for r in rows)


def _load_holds(root: Path) -> tuple[set[str], set[str]]:
    holds, sup = set[str](), set[str]()
    for r in _read_rows(root / "merge-holds.json"):
        k = txt(r, "key")
        if all((r.get("released") is None, k)):
            target = sup if txt(r, "reason").lower().startswith("superseded") else holds
            target.add(k)
    return holds, sup


def _load_closed(root: Path) -> set[str]:
    d1 = _read_rows(root / "decisions.json")
    d2 = _read_rows(root / "archive/decisions.jsonl")
    out = set[str]()
    for r in (*d1, *d2):
        a, b = r.get("cleared") is not None, r.get("status") in TERM
        if any((a, b, r.get("answer"), r.get("local_disposition"))):
            out.add(txt(r, "id"))
    sa = _read_rows(root / "sprawl-approvals.json")
    out |= {txt(r, "decision") for r in sa if r.get("verdict") == "approve"}
    out.discard("")
    return out


def load_io(
    div: str, state_dir: Path | None, live_agents: Collection[str] | None
) -> IoData:
    root = _state_path(state_dir)
    paths = sorted((root / "briefs").glob("*.json"))
    briefs = [r for p in paths for r in _read_rows(p) if r.get("division") == div]
    wt_all = _read_rows(root / "dispatch-worktrees.json")
    wts = [r for r in wt_all if r.get("division") == div]
    holds, sup = _load_holds(root)
    live = {txt(r, "dispatch_id") for r in _read_rows(root / "stop-held.json")} - {""}
    live |= set(filter(None, map(str.strip, live_agents or ())))
    return root, briefs, wts, holds, sup, _load_closed(root), live

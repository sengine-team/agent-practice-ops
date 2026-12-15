"""Communication health detectors for ``agent_ops.garden``."""

from __future__ import annotations

import re
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import divisions, wake

if TYPE_CHECKING:
    from collections.abc import Mapping

    from agent_ops.jsontypes import JsonObject

    type _Divs = Mapping[str, divisions.Division]

_POINTER_S, _INBOX_S = 1800.0, 7200.0
_REPO_RE = re.compile(r"\(repo:\s*([^)]+)\)")
_BRACKET_RE = re.compile(r"\[([^\]]+)\]")
_ADHOC_RE = re.compile(r"^adhoc \(([^)]+)\):")
_SYS_PREFIXES = frozenset(
    {
        "events",
        "ledger",
        "herdr",
        "comms",
        "providers",
        "skills",
        "handoff",
        "systemd",
        "usage",
        "knowledge-nightly-review",
        "conflict",
        "stale",
    }
)


def _pointer_finding(mark: Path, divs: _Divs, now: float) -> str | None:
    try:
        if (now - mark.stat().st_mtime) <= _POINTER_S:
            return None
        target = mark.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    cands = (target, (q := mark.stem), q.removeprefix("agent:"))
    desk = next((d for c in cands if c and (d := divisions.find_desk(c, divs))), None)
    tag = f"desk {divisions.agent_name(desk)}" if desk else "no desk"
    return f"comms: stale pointer >30m [{q}] target={target or '?'} ({tag})"


def _unacked(row: JsonObject, now: float) -> bool:
    ts = row.get("created")
    if row.get("delivered") is not None or isinstance(ts, bool):
        return False
    return isinstance(ts, (int, float)) and (now - ts) > _INBOX_S


def _scan_inboxes(idir: Path, now: float, obs: set[str], splits: set[str]) -> list[str]:
    out: list[str] = []
    for p in sorted(idir.glob("*.json")):
        rows = divisions.read_json_list(p)
        kept = [r for r in rows if r.get("done") is None and r.get("id") not in obs]
        if kept and p.stem.startswith("agent:"):
            splits.add(p.stem)
        if n := sum(_unacked(r, now) for r in kept):
            out.append(f"comms: unacked inbox >2h [{p.stem}] x{n}")
    return out


def scan_comms(state_dir: Path, divs: _Divs, *, now: float) -> list[str]:
    """Flag stale pointers, unacked inbox notices (>2h), and split agent: inboxes."""
    root = state_dir / "handoffs"
    marks = sorted((root / "pointers").glob("*.pointer"))
    splits = {m.stem for m in marks if m.stem.startswith("agent:")}
    out = [f for m in marks if (f := _pointer_finding(m, divs, now))]
    obs = wake.obsolete_decision_receipts(state_dir)
    out.extend(_scan_inboxes(root / "inbox", now, obs, splits))
    found = [
        f"comms: split inbox [{q}] resolves to division {d.name}"
        for q in sorted(splits)
        if (d := divisions.find_desk(q.removeprefix("agent:"), divs))
    ]
    return [*out, *found]


def _match_repo_div(raw: str, loaded: _Divs) -> str | None:
    path, name = Path(raw), Path(raw).name
    for div in loaded.values():
        if any(r == path or r.name == name for r in div.repos):
            return div.name
    best = max(
        (
            (len(p), div.name)
            for div in loaded.values()
            for p in div.repo_prefixes
            if name.startswith(p)
        ),
        default=(0, ""),
    )
    return best[1] or None


def finding_owner(key: str, text: str, default_div: str, loaded: _Divs) -> str:
    """Resolve a finding's owning division, falling back to ``default_div``."""
    if (
        (hit := _REPO_RE.search(text))
        and (raw := hit.group(1).strip()).startswith("/")
        and (owner := _match_repo_div(raw, loaded))
    ):
        return owner
    if hit := _BRACKET_RE.search(text):
        tag = hit.group(1).split("|", 1)[0].strip().removeprefix("agent:")
        if d := divisions.find_desk(tag, loaded):
            return d.name
    head = (
        hit.group(1).strip()
        if (hit := _ADHOC_RE.match(key))
        else key.split(":", 1)[0].strip()
    )
    if head and head not in _SYS_PREFIXES and (owner := _match_repo_div(head, loaded)):
        return owner
    return default_div

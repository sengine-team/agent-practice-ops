"""Append-only JSONL store for commit-to-unit links."""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops.divisions import (
    file_lock,
    make_id,
    read_json_lines,
    read_json_list,
    state_path,
)
from agent_ops.jsontypes import loads_object

if TYPE_CHECKING:
    from collections.abc import Mapping

RECORD_PREFIX = "record:"  # A link implied by a merged dispatch record.


@dataclass(frozen=True)
class Link:
    id: str
    repo: str
    commit: str
    patch_id: str
    plan: str
    unit: str
    dispatch: str
    recorded_by: str
    time: float
    supersedes: str = ""


def state_root() -> Path:
    direct = os.environ.get("AGENT_OPS_STATE_DIR", "").strip()
    return Path(direct).expanduser() if direct else state_path()


def links_path() -> Path:
    return state_root() / "verification" / "links.jsonl"


def text_field(row: Mapping[str, object], key: str) -> str:
    value = row.get(key)
    return value if isinstance(value, str) else ""


def append_row(row: dict[str, object]) -> None:
    path = links_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(row, sort_keys=True)
    with file_lock(path), path.open("a", encoding="utf-8") as handle:
        _ = handle.write(f"{line}\n")


def read_rows() -> list[dict[str, object]]:
    path = links_path()
    if not path.is_file():
        return []
    found: list[dict[str, object]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        raw = loads_object(line)
        if raw is None:
            raise ValueError("unreadable link ledger line")
        found.append(dict(raw))
    return found


def _link(row: dict[str, object]) -> Link | None:
    ident, commit, patch = (text_field(row, k) for k in ("id", "commit", "patch_id"))
    if not (ident and commit and patch) or text_field(row, "retracts"):
        return None
    stamp = row.get("time")
    when = (
        float(stamp)
        if isinstance(stamp, (int, float)) and not isinstance(stamp, bool)
        else 0.0
    )
    return Link(
        ident,
        text_field(row, "repo"),
        commit,
        patch,
        text_field(row, "plan"),
        text_field(row, "unit"),
        text_field(row, "dispatch"),
        text_field(row, "recorded_by"),
        when,
        text_field(row, "supersedes"),
    )


def active_links() -> tuple[Link, ...]:
    cancelled: set[str] = set()
    links: dict[str, Link] = {}
    for row in read_rows():
        if retracts := text_field(row, "retracts"):
            if not text_field(row, "id"):
                raise ValueError("unreadable link ledger line")
            cancelled.add(retracts)
            continue
        if (link := _link(row)) is None:
            raise ValueError("unreadable link ledger line")
        if link.supersedes:
            cancelled.add(link.supersedes)
        links[link.id] = link
    return tuple(link for ident, link in links.items() if ident not in cancelled)


def dispatch_records() -> list[dict[str, object]]:
    return [dict(r) for r in read_json_list(state_root() / "dispatch-worktrees.json")]


def evidence_rows() -> list[dict[str, object]]:
    path = state_root() / "verification" / "evidence.jsonl"
    return [dict(row) for row in read_json_lines(path)]


def retracted_ids() -> set[str]:
    return {text_field(row, "retracts") for row in read_rows()} - {""}


def _retractable(link_id: str) -> bool:
    if not link_id.startswith(RECORD_PREFIX):
        return any(link.id == link_id for link in active_links())
    dispatch = link_id.removeprefix(RECORD_PREFIX)
    return link_id not in retracted_ids() and any(
        text_field(row, "dispatch_id") == dispatch and bool(row.get("plan_links"))
        for row in dispatch_records()
    )


def retract_link(link_id: str, recorded_by: str, *, now: float | None = None) -> str:
    """Retract a ledger link, or the links a merged dispatch record implies."""
    if not _retractable(link_id):
        raise ValueError(f"unknown link: {link_id}")
    moment = time.time() if now is None else now
    ident = make_id("l", moment)
    append_row(
        {
            "id": ident,
            "retracts": link_id,
            "recorded_by": recorded_by,
            "time": moment,
        }
    )
    return ident

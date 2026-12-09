"""Deterministic per-division brief store rolled up by ``agent-runs garden``."""

from __future__ import annotations

import json
import secrets
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Literal

from agent_runs.divisions import Division, atomic_write, state_path
from agent_runs.divisions_match import descendant_names
from agent_runs.jsontypes import JsonObject, is_list

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

Severity = Literal["info", "decision", "blocker"]
SEVERITIES: tuple[Severity, ...] = ("info", "decision", "blocker")


@dataclass(frozen=True)
class BriefInput:
    """Parameters for filing a new division brief."""

    division: str
    title: str
    summary: str
    severity: Severity = "decision"
    repo: str = ""
    run_id: str = ""


@dataclass(frozen=True)
class Brief:
    """One structured status, decision, or blocker filed by a division leader."""

    id: str
    division: str
    title: str
    summary: str
    severity: Severity
    created: float
    repo: str = ""
    run_id: str = ""
    resolved: float | None = None

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "division": self.division,
            "title": self.title,
            "summary": self.summary,
            "severity": self.severity,
            "repo": self.repo,
            "run_id": self.run_id,
            "created": self.created,
            "resolved": self.resolved,
        }


def parse_severity(text: str) -> Severity:
    for sev in SEVERITIES:
        if sev == text:
            return sev
    raise ValueError(
        f"invalid severity {text!r}; expected one of {', '.join(SEVERITIES)}"
    )


def briefs_dir() -> Path:
    return state_path() / "briefs"


def _division_file(division: str) -> Path:
    safe = division.replace("/", "_").strip() or "general"
    return briefs_dir() / f"{safe}.json"


def _as_brief(raw: object) -> Brief | None:
    if not isinstance(raw, JsonObject):
        return None
    bid = raw.get("id")
    div = raw.get("division")
    title = raw.get("title")
    summary = raw.get("summary")
    sev_raw = raw.get("severity")
    created = raw.get("created")
    if not (
        isinstance(bid, str)
        and isinstance(div, str)
        and isinstance(title, str)
        and isinstance(summary, str)
        and isinstance(sev_raw, str)
        and isinstance(created, (int, float))
    ):
        return None
    try:
        sev = parse_severity(sev_raw)
    except ValueError:
        sev = "decision"
    resolved_raw = raw.get("resolved")
    resolved = float(resolved_raw) if isinstance(resolved_raw, (int, float)) else None
    repo_raw = raw.get("repo")
    run_raw = raw.get("run_id")
    return Brief(
        id=bid,
        division=div,
        title=title,
        summary=summary,
        severity=sev,
        created=float(created),
        repo=repo_raw if isinstance(repo_raw, str) else "",
        run_id=run_raw if isinstance(run_raw, str) else "",
        resolved=resolved,
    )


def _read_file(path: Path) -> list[Brief]:
    if not path.is_file():
        return []
    try:
        data: object = json.loads(
            path.read_text(encoding="utf-8"), object_pairs_hook=JsonObject
        )
    except (OSError, json.JSONDecodeError):
        return []
    if not is_list(data):
        return []
    return [item for raw in data if (item := _as_brief(raw)) is not None]


def _write_file(path: Path, items: list[Brief]) -> None:
    payload = json.dumps([item.to_dict() for item in items], indent=2) + "\n"
    atomic_write(path, payload)


def _new_id(moment: float) -> str:
    stamp = datetime.fromtimestamp(moment, tz=UTC).strftime("%Y%m%d-%H%M")
    return f"b-{stamp}-{secrets.token_hex(2)}"


def add_brief(item: BriefInput, *, now: float | None = None) -> Brief:
    """Append a new open brief to ``item.division``'s store."""
    moment = time.time() if now is None else now
    created = Brief(
        id=_new_id(moment),
        division=item.division,
        title=item.title.strip(),
        summary=item.summary.strip(),
        severity=item.severity,
        created=moment,
        repo=item.repo.strip(),
        run_id=item.run_id.strip(),
    )
    target = _division_file(item.division)
    existing = _read_file(target)
    existing.append(created)
    _write_file(target, existing)
    return created


def list_briefs(
    division: str | None = None,
    *,
    include_resolved: bool = False,
    divisions: Mapping[str, Division] | None = None,
) -> list[Brief]:
    """Return briefs across all divisions or one division (including children)."""
    folder = briefs_dir()
    if not folder.is_dir():
        return []
    allowed: set[str] | None = None
    if division is not None:
        allowed = (
            set(descendant_names(division, divisions))
            if divisions is not None
            else {division}
        )
    found: list[Brief] = []
    for path in sorted(folder.glob("*.json")):
        for brief in _read_file(path):
            if allowed is not None and brief.division not in allowed:
                continue
            if not include_resolved and brief.resolved is not None:
                continue
            found.append(brief)
    found.sort(key=lambda b: b.created, reverse=True)
    return found


def resolve_brief(brief_id: str, *, now: float | None = None) -> Brief | None:
    """Mark ``brief_id`` resolved in its division store and return it."""
    folder = briefs_dir()
    if not folder.is_dir():
        return None
    moment = time.time() if now is None else now
    for path in sorted(folder.glob("*.json")):
        items = _read_file(path)
        for idx, brief in enumerate(items):
            if brief.id != brief_id:
                continue
            updated = Brief(
                id=brief.id,
                division=brief.division,
                title=brief.title,
                summary=brief.summary,
                severity=brief.severity,
                created=brief.created,
                repo=brief.repo,
                run_id=brief.run_id,
                resolved=moment,
            )
            items[idx] = updated
            _write_file(path, items)
            return updated
    return None

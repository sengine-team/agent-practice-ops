"""Deterministic per-division brief store rolled up by ``agent-ops garden``."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from agent_ops.divisions import (
    Division,
    file_lock,
    make_id,
    read_json_list,
    state_path,
    write_json_list,
)
from agent_ops.divisions_match import descendant_names
from agent_ops.sidecars import (
    readonly_dispatch_reason as readonly_dispatch_reason,
)

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

    from agent_ops.jsontypes import JsonObject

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


def _as_brief(raw: JsonObject) -> Brief | None:
    bid, div = raw.get("id"), raw.get("division")
    title, summary = raw.get("title"), raw.get("summary")
    sev_raw, created = raw.get("severity"), raw.get("created")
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
    repo_raw, run_raw = raw.get("repo"), raw.get("run_id")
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


def _read_briefs(path: Path) -> list[Brief]:
    return [
        item for raw in read_json_list(path) if (item := _as_brief(raw)) is not None
    ]


def add_brief(item: BriefInput, *, now: float | None = None) -> Brief:
    """Append a new open brief to ``item.division``'s store."""
    moment = time.time() if now is None else now
    created = Brief(
        id=make_id("b", moment),
        division=item.division,
        title=item.title.strip(),
        summary=item.summary.strip(),
        severity=item.severity,
        created=moment,
        repo=item.repo.strip(),
        run_id=item.run_id.strip(),
    )
    target = _division_file(item.division)
    with file_lock(target):
        existing = _read_briefs(target)
        existing.append(created)
        write_json_list(target, [b.to_dict() for b in existing])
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
        for brief in _read_briefs(path):
            if allowed is not None and brief.division not in allowed:
                continue
            if not include_resolved and brief.resolved is not None:
                continue
            found.append(brief)
    found.sort(key=lambda b: b.created, reverse=True)
    return found


def auto_brief_on_stop(
    environ: Mapping[str, str], *, now: float | None = None
) -> Brief | None:
    """File an idempotent fallback brief when a dispatched worker stops silently."""
    dispatch_id = environ.get("AGENT_OPS_DISPATCH_ID", "").strip()
    division = (
        environ.get("AGENT_OPS_DIVISION", "").strip()
        or environ.get("AGENT_RUNS_DIVISION", "").strip()
    )
    if not dispatch_id or not division:
        return None
    target = _division_file(division)
    with file_lock(target):
        existing = _read_briefs(target)
        if any(b.run_id == dispatch_id for b in existing):
            return None
        moment = time.time() if now is None else now
        repo = environ.get("AGENT_OPS_REPO", "").strip()
        created = Brief(
            id=make_id("b", moment),
            division=division,
            title=f"Dispatched worker stopped ({repo or dispatch_id})",
            summary=(
                f"Worker {dispatch_id} stopped without filing a manual brief; "
                "inspect its pane or git status if action is needed."
            ),
            severity="info",
            created=moment,
            repo=repo,
            run_id=dispatch_id,
        )
        existing.append(created)
        write_json_list(target, [b.to_dict() for b in existing])
        return created


def resolve_brief(brief_id: str, *, now: float | None = None) -> Brief | None:
    """Mark ``brief_id`` resolved in its division store and return it."""
    folder = briefs_dir()
    if not folder.is_dir():
        return None
    moment = time.time() if now is None else now
    for path in sorted(folder.glob("*.json")):
        with file_lock(path):
            items = _read_briefs(path)
            for idx, brief in enumerate(items):
                if brief.id != brief_id:
                    continue
                updated = Brief(
                    brief.id,
                    brief.division,
                    brief.title,
                    brief.summary,
                    brief.severity,
                    brief.created,
                    brief.repo,
                    brief.run_id,
                    resolved=moment,
                )
                items[idx] = updated
                write_json_list(path, [b.to_dict() for b in items])
                return updated
    return None

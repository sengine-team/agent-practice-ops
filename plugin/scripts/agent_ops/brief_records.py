"""Structured briefs and their on-disk representation."""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from agent_ops.jsontypes import JsonObject

Severity = Literal["info", "decision", "blocker"]
INTEGRATION_BLOCKER_PREFIX = "Dispatch integration deferred for "
SEVERITIES: tuple[Severity, ...] = ("info", "decision", "blocker")
_PASS_RE = re.compile(r"\A(?!.*gate: fail).*gate: pass", re.I | re.S)
_SHA_RE = re.compile(r"(?i)(?<![0-9a-f])commit:\s*[0-9a-f]{40,64}(?![0-9a-f])")
_HOLD_RE = re.compile(r"(?:^|[.;]\s+)hold:[ \t]*([^\n.;]+)", re.I | re.M)


@dataclass(frozen=True)
class BriefInput:
    """Parameters for filing a new division brief."""

    division: str
    title: str
    summary: str
    severity: Severity = "decision"
    repo: str = ""
    run_id: str = ""
    notify: bool = True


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

    @property
    def status(self) -> str:
        return "resolved" if self.resolved is not None else "open"

    @property
    def is_worker_result(self) -> bool:
        """Identify dispatch results without counting the automatic Stop notice."""
        legacy_pfx = f"Worker {self.run_id} stopped without filing a manual brief;"
        return (
            bool(self.run_id)
            and self.summary != stop_summary(self.run_id)
            and not self.summary.startswith(legacy_pfx)
        )

    @property
    def is_integration_blocker(self) -> bool:
        return (self.severity, self.title) == (
            "blocker",
            f"{INTEGRATION_BLOCKER_PREFIX}{self.repo}",
        )

    @property
    def has_hold(self) -> bool:
        matches = _HOLD_RE.findall(f"{self.title}\n{self.summary}".lower())
        return bool(set(map(str.strip, matches)) - {"", "none", "no", "n/a"})

    @property
    def wakes_desk(self) -> bool:
        """True when filing this brief should wake its division desk."""
        if self.severity != "info" or not self.is_worker_result:
            return self.severity != "info"
        text = f"{self.title}\n{self.summary}"
        return not (
            _PASS_RE.search(text) and _SHA_RE.search(text) and not self.has_hold
        )

    def wake_reason(self) -> str:
        """Format the canonical brief wake reason string."""
        tag = f"[{self.severity}] {self.run_id or '-'}"
        return f"brief {self.id} {tag}: {self.title}"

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


def filter_briefs(
    items: list[Brief], status: str, severities: frozenset[str]
) -> list[Brief]:
    return [
        item
        for item in items
        if status in ("all", item.status)
        and (not severities or item.severity in severities)
    ]


def resolve_heartbeats(items: list[Brief], result: Brief) -> list[Brief]:
    return [
        replace(b, resolved=result.created)
        if b.run_id == result.run_id and not b.is_worker_result and b.resolved is None
        else b
        for b in items
    ]


def parse_severity_filter(text: str) -> frozenset[str]:
    return frozenset(parse_severity(word.strip()) for word in text.split(","))


def brief_from_json(raw: JsonObject) -> Brief | None:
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


_HEARTBEAT_PREFIX = "Dispatched worker ended a turn"


def is_heartbeat_brief(brief: Brief) -> bool:
    """Identify automatic end-of-turn worker heartbeat notices."""
    if brief.title.startswith(_HEARTBEAT_PREFIX):
        return True
    return bool(brief.run_id) and not brief.is_worker_result


def stop_summary(dispatch_id: str) -> str:
    return (
        f"Worker {dispatch_id} ended a turn without filing a manual brief. "
        "Completion is unconfirmed."
    )


def decision_owned(rows: list[JsonObject], brief_id: str) -> bool:
    """Return True when ``brief_id`` has an open qualified/active decision row."""
    return any(
        r.get("id") == brief_id
        and r.get("cleared") is None
        and any(r.get(k) for k in ("provenance", "active", "answer"))
        for r in rows
    )

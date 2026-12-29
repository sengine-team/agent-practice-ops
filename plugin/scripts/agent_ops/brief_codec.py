"""Brief codec."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from agent_ops.json_fields import text_entries

if TYPE_CHECKING:
    from agent_ops.jsontypes import JsonObject


Severity = Literal["info", "decision", "blocker"]

INTEGRATION_BLOCKER_PREFIX = "Dispatch integration deferred for "
READY_WORK_PREFIX = "Ready-work check "

SEVERITIES: tuple[Severity, ...] = ("info", "decision", "blocker")

_SEVERITY_VALUES: dict[str, Severity] = dict(zip(SEVERITIES, SEVERITIES, strict=True))

PASS_RE = re.compile(r"\A(?!.*gate: fail).*gate: pass", re.IGNORECASE | re.DOTALL)

_HOLD_RE = re.compile(
    r"(?:^|[.;]\s+)hold:[ \t]*([^\n.;]+)", re.IGNORECASE | re.MULTILINE
)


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
    work: str = ""
    handoff_id: str = ""
    key: str = ""
    source_division: str = ""
    backfill: bool = False
    filed_by: str = ""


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
    merged_into: str | None = None
    entries: tuple[str, ...] = ()
    """The original summary, then each refiled update, when the brief was refiled."""

    work: str = ""
    handoff_id: str = ""
    key: str = ""
    source_division: str = ""
    backfill: bool = False
    filed_by: str = ""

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
    def is_ready_work(self) -> bool:
        """The title marks a ready-work receipt."""
        return self.title.startswith(READY_WORK_PREFIX)

    @property
    def ready_work_key(self) -> str | None:
        """A receipt's first line, when it is exactly its division's snapshot key."""
        if not self.is_ready_work:
            return None
        first = self.summary.partition("\n")[0].strip()
        key = rf"ready-work:{re.escape(self.division)}:[0-9a-f]{{12}}"
        return first if re.fullmatch(key, first) else None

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
    def needs_attention(self) -> bool:
        """True for a blocker, a decision, a failed gate or a hold."""
        failed = "gate: fail" in f"{self.title}\n{self.summary}".lower()
        return self.severity != "info" or failed or self.has_hold

    @property
    def wakes_desk(self) -> bool:
        """True for briefs needing attention, work=action, or non-quiet worker results.

        Quiet results stay in the ledger without an immediate desk wake.
        """
        if self.work == "action" or self.needs_attention:
            return True
        return self.is_worker_result and not self.is_quiet_result

    @property
    def is_quiet_result(self) -> bool:
        """True for info briefs that auto-ack once their dispatch merges."""
        if self.needs_attention or self.work == "action":
            return False
        return self.work == "history" or bool(
            PASS_RE.search(f"{self.title}\n{self.summary}")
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
            **(
                {"merged_into": self.merged_into}
                if self.merged_into is not None
                else {}
            ),
            "entries": list(self.entries),
            **(
                {"key": self.key, "source_division": self.source_division}
                if self.key
                else {}
            ),
            **({"backfill": True} if self.backfill else {}),
            **{
                name: value
                for name, value in (
                    ("work", self.work),
                    ("handoff_id", self.handoff_id),
                    ("filed_by", self.filed_by),
                )
                if value
            },
        }


def parse_severity(text: str) -> Severity:
    severity = _SEVERITY_VALUES.get(text)
    if severity is None:
        raise ValueError(
            f"invalid severity {text!r}; expected one of {', '.join(SEVERITIES)}"
        )
    return severity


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
    resolved_raw = raw.get("resolved")
    resolved = float(resolved_raw) if isinstance(resolved_raw, (int, float)) else None
    repo_raw, run_raw = raw.get("repo"), raw.get("run_id")
    merged_into = raw.get("merged_into")
    return Brief(
        id=bid,
        division=div,
        title=title,
        summary=summary,
        severity=_SEVERITY_VALUES.get(sev_raw, "decision"),
        created=float(created),
        repo=repo_raw if isinstance(repo_raw, str) else "",
        run_id=run_raw if isinstance(run_raw, str) else "",
        resolved=resolved,
        merged_into=merged_into if isinstance(merged_into, str) else None,
        entries=text_entries(raw.get("entries")),
        key=str(raw.get("key", "")),
        source_division=str(raw.get("source_division", "")),
        backfill=raw.get("backfill") is True,
        filed_by=str(raw.get("filed_by", "")),
        work=str(raw.get("work", "")),
        handoff_id=str(raw.get("handoff_id", "")),
    )


_HEARTBEAT_PREFIX = "Dispatched worker ended a turn"


def is_heartbeat_brief(brief: Brief) -> bool:
    """Identify automatic end-of-turn worker heartbeat notices."""
    if brief.key:
        return False
    if brief.title.startswith(_HEARTBEAT_PREFIX):
        return True
    return bool(brief.run_id) and not brief.is_worker_result


def stop_summary(dispatch_id: str) -> str:
    return (
        f"Worker {dispatch_id} ended a turn without filing a manual brief. "
        "Completion is unconfirmed."
    )

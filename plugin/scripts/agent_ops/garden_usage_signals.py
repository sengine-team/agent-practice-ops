"""Summarize scoped Garden evidence without retaining prompts or tool input."""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from agent_ops.token_usage import parse_timestamp

if TYPE_CHECKING:
    from collections.abc import Mapping, Set

_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:/-]{0,127}\Z")
POLICY_PREFIX = "Claude heavyweight inheritance ["


def identifier(value: object) -> str:
    return value if isinstance(value, str) and _ID.fullmatch(value) else ""


def window_date(stamp: float) -> str:
    try:
        return datetime.fromtimestamp(stamp, UTC).isoformat()
    except (ValueError, OverflowError, OSError):
        return f"epoch {stamp:g}"


@dataclass(frozen=True)
class Window:
    cutoff: float
    now: float

    @staticmethod
    def timestamp(raw: object) -> float | None:
        try:
            return parse_timestamp(raw)
        except (OverflowError, OSError):
            return None

    def includes(self, stamp: float | None) -> bool:
        return stamp is not None and self.cutoff <= stamp <= self.now

    def eligible(self, raw: object) -> bool:
        stamp = self.timestamp(raw)
        return stamp is None or self.includes(stamp)


@dataclass(frozen=True)
class Child:
    call_id: str
    agent_id: str
    role: str
    stamp: float | None
    requested: str
    parent: str
    resolved: str
    observed: str
    observed_models: tuple[str, ...]
    partial: bool
    provenance: str
    status: str


@dataclass(frozen=True)
class Request:
    basis: str
    cache: str
    denominator: int
    components: dict[str, int]


@dataclass(frozen=True)
class PromptFile:
    path: str
    scope: str
    size: int | None
    contained: bool = True


@dataclass(frozen=True)
class Load:
    event_id: str
    path: str
    component: str
    byte_count: int | None
    in_window: bool

    @property
    def tokens(self) -> float | None:
        return (
            self.byte_count / 4
            if self.byte_count is not None and self.component
            else None
        )


@dataclass(frozen=True)
class Session:
    key: str
    division: str
    host: str
    partial: bool
    children: tuple[Child, ...] = ()
    requests: tuple[Request | None, ...] = ()
    loads: tuple[Load, ...] = ()

    def loaded_paths(self) -> set[str]:
        return {row.path for row in self.loads if row.in_window}


def coverage(eligible: int, observed: int) -> dict[str, int]:
    return {"eligible": eligible, "observed": observed, "unknown": eligible - observed}


def measured_shares(sessions: tuple[Session, ...]) -> list[dict[str, object]]:
    grouped: dict[tuple[str, str, str], list[Request]] = defaultdict(list)
    for session in sessions:
        for request in session.requests:
            if request is not None:
                grouped[session.host, request.basis, request.cache].append(request)
    rows: list[dict[str, object]] = []
    for (host, basis, cache), requests in sorted(grouped.items()):
        totals: dict[str, tuple[int, int, int]] = {}
        for request in requests:
            for component, value in request.components.items():
                numerator, denominator, count = totals.get(component, (0, 0, 0))
                totals[component] = (
                    numerator + value,
                    denominator + request.denominator,
                    count + 1,
                )
        for component, (numerator, denominator, count) in sorted(totals.items()):
            rows.append(
                {
                    "host": host,
                    "basis": basis,
                    "cache": cache,
                    "component": component,
                    "tokens": numerator,
                    "input_tokens": denominator,
                    "share": numerator / denominator,
                    "coverage": coverage(len(requests), count),
                }
            )
    return rows


@dataclass(frozen=True)
class Report:
    window: Window
    sessions: tuple[Session, ...]
    files: tuple[PromptFile, ...]
    policies: Mapping[str, str]
    inventory_partial: bool = False

    def scoped(self, names: Set[str] | None) -> Report:
        if names is None:
            return self
        return Report(
            self.window,
            tuple(s for s in self.sessions if s.division in names),
            tuple(f for f in self.files if not f.scope or f.scope in names),
            self.policies,
            self.inventory_partial,
        )

    def collect_findings(self, grouped: dict[str, list[str]]) -> list[str]:
        findings = self.findings()
        for name, items in findings.items():
            grouped.setdefault(name, []).extend(items)
        return [item for items in findings.values() for item in items]

    def findings(self) -> dict[str, list[str]]:
        counts: dict[tuple[str, str, str], set[tuple[str, str]]] = defaultdict(set)
        for session in self.sessions:
            if session.host != "claude" or not identifier(session.division):
                continue
            for child in session.children:
                policy = self.policies.get(child.role)
                verified = child.status == "verified" and child.observed.startswith(
                    "claude-opus-"
                )
                if policy and verified and self.window.includes(child.stamp):
                    counts[session.division, child.role, policy].add(
                        (session.key, child.agent_id)
                    )
        grouped: dict[str, list[str]] = defaultdict(list)
        for (division, role, policy), samples in sorted(counts.items()):
            if len(samples) >= 2:
                grouped[division].append(
                    f"{POLICY_PREFIX}{division}] claude/{role} policy={policy} x{len(samples)}"
                )
        return dict(grouped)

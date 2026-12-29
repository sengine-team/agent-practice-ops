"""Pure cause keys for the consolidation preview."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from hashlib import sha256
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from agent_ops.handoff_records import Handoff


class BriefFields(Protocol):
    """The brief fields a key reads, so callers supply their own decoder."""

    @property
    def division(self) -> str: ...
    @property
    def title(self) -> str: ...
    @property
    def summary(self) -> str: ...
    @property
    def severity(self) -> str: ...
    @property
    def repo(self) -> str: ...
    @property
    def ready_work_key(self) -> str | None: ...


_CLASS = re.compile(
    r"^Class-Level Architecture Finding \[[^\]\n]+\] '([^'\n]+)' 'path:([^'\n]+)'"
)
_GUARDRAIL = re.compile(r"^Garden guardrail dispatched: ([^:]+): (.+)$")
_GATE = re.compile(r"gate:\s*(?:pass|fail)", re.IGNORECASE)
_REVISIONS = re.compile(r"\b[0-9a-f]{7,}\b")
_OWNER_HANDOFF = re.compile(
    r"^owner(?:\s*:|\s+answer\b)|\bowner[- ](?:initiated|request(?:ed)?|directive|direction|order|asked|rule)\b",
    re.IGNORECASE,
)
_INTEGERS = re.compile(r"\b\d+\b")


@dataclass(frozen=True, order=True)
class CauseKey:
    """The fields printed for each deterministic group."""

    division: str
    rule: str
    digest: str


def _key(division: str, rule: str, *parts: str) -> CauseKey:
    encoded = json.dumps((rule, division, *parts)).encode()
    return CauseKey(division, rule, sha256(encoded).hexdigest()[:24])


def _normalize(text: str, repo: str) -> str:
    root = repo.rstrip("/")
    if root.startswith("/"):
        text = re.sub(rf"(?<![\w./-]){re.escape(root)}/", "", text)
    text = " ".join(text.lower().split())
    return _INTEGERS.sub("<n>", _REVISIONS.sub("<sha>", text))


def brief_key(brief: BriefFields, *, summary: str | None = None) -> CauseKey | None:
    """Keep gate markers in either field out of every rule.

    The merge reads the newest gate brief for a full commit hash, and keys
    drop hashes, so folding two gate briefs would lose the newer commit.
    """
    if getattr(brief, "key", ""):
        return None
    body = brief.summary if summary is None else summary
    if _GATE.search(f"{brief.title}\n{body}"):
        return None
    if match := _GUARDRAIL.fullmatch(brief.title):
        source, finding = match.groups()
        return _key(
            brief.division,
            "guardrail-dispatched",
            _normalize(source, brief.repo),
            _normalize(finding, brief.repo),
        )
    title = _normalize(brief.title, brief.repo)
    if brief.title.startswith("Ready-work check "):
        own = (brief.ready_work_key,) if brief.ready_work_key else ()
        return _key(brief.division, "ready-work", title, *own)
    return _key(
        brief.division,
        "exact",
        "brief",
        brief.severity,
        brief.repo,
        title,
        _normalize(body, brief.repo),
    )


def _escalation_ids(message: str) -> tuple[str, ...]:
    ids: set[str] = set()
    for line in message.splitlines():
        if line.startswith("Digest: "):
            continue
        if line.startswith("L3 dispatched "):
            _, marker, key = line.partition(": ")
            if not marker or not key:
                return ()
            ids.add(key)
            continue
        label, marker, keys = line.partition("): ")
        if not marker or not label.startswith(
            ("L2 (", "L3 fallback (", "L3 remaining (")
        ):
            return ()
        _, _, raw_count = label.rpartition("(")
        entries = keys.split("; ")
        if raw_count != str(len(entries)) or " more)" in keys or not all(entries):
            return ()
        ids.update(entries)
    return tuple(sorted(ids))


def handoff_key(item: Handoff) -> CauseKey | None:
    """Key handoffs only when the stored record identifies their cause."""
    if (
        item.live_hosts
        or item.live_checks
        or item.rollout
        or item.damaged_rollout
        or _OWNER_HANDOFF.search(f"{item.title}\n{item.message}")
    ):
        return None
    if item.title.startswith("Class-Level Architecture Finding"):
        match = _CLASS.match(item.message)
        if match is None:
            return None
        repo, target = match.groups()
        return _key(
            item.division,
            "class-finding",
            repo,
            target.removeprefix(f"{repo}/"),
            item.run_length,
        )
    if item.title.startswith("Garden escalation ("):
        ids = _escalation_ids(item.message)
        return _key(item.division, "garden-escalation", *ids) if ids else None
    if item.id.startswith("garden-sprawl-") or "Refactor Sprawl debt in " in item.title:
        # Intake files one record per rule and division, so none need grouping.
        # Older per-path records are repo-wide and truncate their module lists.
        return None
    return _key(
        item.division,
        "exact",
        "handoff",
        item.repo,
        item.run_length,
        item.after_handoff,
        str(item.inbox),
        _normalize(item.title, item.repo),
        _normalize(item.message, item.repo),
    )

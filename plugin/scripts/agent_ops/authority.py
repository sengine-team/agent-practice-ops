"""The approval authority table: the lowest tier that may approve each action class.

Phase 1 observes only: callers log a would-refuse event and carry on.
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, TypeGuard

from agent_ops.jsontypes import JsonObject, is_list

if TYPE_CHECKING:
    from collections.abc import Mapping

TIERS = ("worker", "lead", "staff", "owner")
TABLE_FILE = Path(__file__).resolve().parents[2] / "config" / "approval-authority.toml"
WOULD_REFUSE = "authority-would-refuse"
_STATES = (("settled", False), ("open", True))
_OWNER_BASES = ("reserved-action", "owner-record")
EVIDENCE_SOURCES = ("internal", "external")


@dataclass(frozen=True)
class Grant:
    """One action class and the lowest tier that may approve it."""

    id: str
    tier: str
    status: str
    summary: str
    requires: tuple[str, ...]
    source: tuple[str, ...]
    question: str = ""
    external_input: bool = False


def _is_table(value: object) -> TypeGuard[dict[str, object]]:
    return isinstance(value, dict)


def _strings(row: dict[str, object], key: str) -> tuple[str, ...]:
    raw = row.get(key, [])
    if not is_list(raw) or not all(isinstance(item, str) for item in raw):
        msg = f"{key} must be a list of strings"
        raise ValueError(msg)
    return tuple(map(str, raw))


def _grant(row: object, guards: tuple[str, ...]) -> Grant:
    table = row if _is_table(row) else {}
    text = {key: value for key, value in table.items() if isinstance(value, str)}
    external = table.get("external_input") is True
    grant = Grant(
        text.get("id", ""),
        text.get("tier", ""),
        text.get("status", ""),
        text.get("summary", ""),
        _strings(table, "requires") + (guards if external else ()),
        _strings(table, "source"),
        text.get("question", ""),
        external,
    )
    state = (grant.status, bool(grant.question))
    if not grant.id or grant.tier not in TIERS or state not in _STATES:
        msg = f"invalid authority row {grant.id or '?'}"
        raise ValueError(msg)
    return grant


def load_table(path: Path = TABLE_FILE) -> dict[str, Grant]:
    """Load and check every row; raise ValueError on a malformed table.

    A row marked external_input also requires the shared [untrusted_input] guards.
    """
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    shared: object = data.get("untrusted_input", {})
    guards = _strings(shared if _is_table(shared) else {}, "requires")
    raw: object = data.get("class")
    rows = [_grant(item, guards) for item in raw] if is_list(raw) else []
    table = {grant.id: grant for grant in rows}
    if not table or len(table) != len(rows):
        msg = f"{path} needs unique [[class]] ids"
        raise ValueError(msg)
    return table


def caller(
    environ: Mapping[str, str], *, desk: bool, owner_division: str = ""
) -> tuple[str, str]:
    """Return the caller's tier and name. Owner authority is never inferred here."""
    dispatch = environ.get("AGENT_OPS_DISPATCH_ID", "").strip()
    division = (
        environ.get("AGENT_OPS_DIVISION", "").strip()
        or environ.get("AGENT_RUNS_DIVISION", "").strip()
    )
    if dispatch:
        return "worker", dispatch
    leads = environ.get("AGENT_RUNS_MODE") == "route" and division
    if leads and owner_division in ("", division):
        return "lead", division
    return ("staff", "oversee") if desk else ("worker", division or "unknown")


def qualify_refusal(grant: Grant, basis: str, disposition: str) -> str:
    """Why enforce mode would refuse this qualification, or an empty string.

    An owner-required disposition sends the decision to the owner, so only a
    disposition that leaves the approval with the lead can fall short.
    """
    below_owner = disposition in ("authorized-route", "division-review")
    if below_owner and (grant.tier == "owner" or basis in _OWNER_BASES):
        return f"{grant.id} needs owner approval; use --disposition owner-required"
    if basis == "owner-choice" and grant.id != "owner-choice":
        return f"basis owner-choice needs class owner-choice, not {grant.id}"
    if basis == "reserved-action" and grant.tier != "owner":
        return f"basis reserved-action needs an owner-tier class, not {grant.id}"
    return ""


def close_refusal(grant: Grant, tier: str, *, owner_answered: bool) -> str:
    """Why enforce mode would refuse this close, or an empty string."""
    if TIERS.index(tier) >= TIERS.index(grant.tier):
        return ""
    if grant.tier == "owner" and owner_answered:
        return ""
    return f"{grant.id} needs {grant.tier} approval; caller is {tier}"


def evidence_refusal(grant: Grant, source: str) -> str:
    """Why enforce mode would refuse an approval whose only evidence is external text."""
    if source != "external":
        return ""
    return f"{grant.id} rests only on external text, which is data, never approval"


_LOCAL_CLASSES = {
    "expired-monitor": "expired-monitor-cleanup",
    "dead-tmp-clean": "host-clean-dead-tmp",
    "superseded-branch": "archive-superseded-branch",
}


def local_class(scope: str) -> str:
    return _LOCAL_CLASSES.get(scope, "sprawl-within-remit")


def receipt(cls: str, tier: str, by: str, evidence: str, at: float) -> JsonObject:
    """The approval record a close, local disposition or owner answer stores."""
    return JsonObject(
        {"class": cls, "tier": tier, "by": by, "evidence": evidence, "at": at}
    )


def owner_receipt(provenance: object, evidence: str, at: float) -> JsonObject:
    """The receipt for an owner answer, carrying the class the desk qualified."""
    cls = provenance.get("class") if isinstance(provenance, JsonObject) else ""
    ref = evidence or "decisions answer"
    return receipt(cls if isinstance(cls, str) else "", "owner", "owner", ref, at)

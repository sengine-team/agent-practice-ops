"""Read the owner-configured Sprawl remit for a division and repository."""

from __future__ import annotations

import datetime
import json
import tomllib
from typing import TYPE_CHECKING, TypeGuard

from agent_ops import divisions, sprawl_scopes
from agent_ops.jsontypes import is_list

if TYPE_CHECKING:
    from pathlib import Path

type BaselineSections = dict[str, dict[str, dict[str, object]]]

KINDS = frozenset(
    {
        "plan-budget",
        "redesign",
        "limit-weakening",
        "edge",
        "new-module",
        "capability",
        "accepted-cap",
        "external-dep",
    }
)
_DEFAULT_MAX_ACCEPTED = 20


def is_table(value: object) -> TypeGuard[dict[str, object]]:
    """Whether a decoded TOML value is a table."""
    return isinstance(value, dict)


def read_toml(path: Path) -> dict[str, object] | None:
    """Read a TOML file into a table, or None on read or parse error."""
    try:
        with path.open("rb") as source:
            loaded: object = tomllib.load(source)
    except (OSError, ValueError):
        return None
    return loaded if is_table(loaded) else None


def max_accepted(root: Path) -> int | None:
    """Configured ``[guardrails] max_accepted`` (default 20), or None when invalid."""
    loaded = read_toml(root / "agent-practice-sprawl.toml")
    raw = None if loaded is None else loaded.get("guardrails", {})
    if not is_table(raw):
        return None
    limit = sprawl_scopes.MAX_ACCEPTED_EXPIRY_DAYS
    expiry = sprawl_scopes.opt_int(raw.get("max_expiry_days", limit))
    value = sprawl_scopes.opt_int(raw.get("max_accepted", _DEFAULT_MAX_ACCEPTED))
    return value if expiry is not None and expiry <= limit else None


def baseline_sections(root: Path) -> BaselineSections | None:
    """Decoded ``sections`` table from ``baseline.json``; ``{}`` if absent, None if bad."""
    path = root / ".agent-practice-sprawl/baseline.json"
    if not path.exists():
        return {}
    try:
        raw: object = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    sections = raw.get("sections") if is_table(raw) else None
    if not is_table(sections) or not all(is_table(v) for v in sections.values()):
        return None
    return {
        name: {k: v for k, v in entries.items() if is_table(v)}
        for name, entries in sections.items()
        if is_table(entries)
    }


def baseline_edges(root: Path) -> set[str]:
    """The edge identities recorded in ``root``'s Sprawl baseline."""
    return set((baseline_sections(root) or {}).get("edges", ()))


def added_edges_bounded(main: Path, tree: Path) -> bool:
    """Whether every newly added accepted baseline entry is an edge expiring <= 90d."""
    main_sec, tree_sec = baseline_sections(main), baseline_sections(tree)
    if main_sec is None or tree_sec is None:
        return False
    today = datetime.datetime.now().astimezone().date()
    return all(
        sec == "edges" and sprawl_scopes.valid_edge_expiry(entry, today)
        for sec, entries in tree_sec.items()
        if sec != "exceptions"
        for ident, entry in entries.items()
        if entry.get("accepted") is not None
        and main_sec.get(sec, {}).get(ident, {}).get("accepted") is None
    )


def _target(item: dict[str, object]) -> str | None:
    if "target" not in item:
        return ""
    value = item["target"]
    return (
        value if isinstance(value, str) and value.strip() and "repo" in item else None
    )


def delegation_refs(repo: Path, division: str) -> set[tuple[str, str, str]]:
    loaded = read_toml(divisions.config_path())
    entries: object = None if loaded is None else loaded.get("sprawl_delegations")
    if not is_list(entries):
        return set()

    refs: set[tuple[str, str, str]] = set()
    for item in entries:
        if not is_table(item) or item.get("division") != division:
            continue
        if item.get("repo", str(repo)) != str(repo):
            continue
        kinds: object = item.get("kinds")
        evidence: object = item.get("evidence")
        target = _target(item)
        if (
            is_list(kinds)
            and isinstance(evidence, str)
            and evidence.strip()
            and target is not None
        ):
            refs.update(
                (kind, evidence, target)
                for kind in kinds
                if isinstance(kind, str) and kind in KINDS
            )
    return refs

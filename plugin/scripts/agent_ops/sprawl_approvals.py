"""Supply verified, checkout-bound Sprawl grants to managed workflows."""

from __future__ import annotations

import os
import re
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

from agent_ops import briefs, divisions, divisions_match
from agent_ops.sprawl_delegations import delegation_refs

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

CONTEXT_ENV = "AGENT_PRACTICE_SPRAWL_APPROVAL_CONTEXT"
ROOT_ENV = "AGENT_PRACTICE_SPRAWL_APPROVAL_ROOT"
_ID = re.compile(r"[A-Za-z0-9_.-]+")


def _text(row: Mapping[str, object], key: str) -> str:
    value = row.get(key)
    return value if isinstance(value, str) and value.strip() else ""


def _valid_target(kind: str, target: str) -> bool:
    if kind == "redesign":
        return _ID.fullmatch(target) is not None
    if not target or not target.isprintable() or "=" in target or "\\" in target:
        return False
    path = PurePosixPath(target)
    return (
        not path.is_absolute()
        and ".." not in path.parts
        and path.suffix == ".md"
        and path.as_posix() == target
    )


def _supports(
    brief: briefs.Brief | None, repo: Path, scope: str, severity: briefs.Severity
) -> bool:
    return (
        brief is not None
        and brief.severity == severity
        and brief.repo == str(repo)
        and scope in brief.summary.splitlines()
    )


def _verified_grants(
    records: Sequence[Mapping[str, object]], repo: Path, division: str
) -> set[str]:
    delegated = delegation_refs(repo, division)
    if not delegated:
        return set()
    evidence = {brief.id: brief for brief in briefs.list_briefs(include_resolved=True)}
    decisions = {
        key: brief for key, brief in evidence.items() if brief.division == division
    }
    grants: set[str] = set()
    for row in records:
        kind = _text(row, "kind")
        target = _text(row, "target")
        delegation = _text(row, "delegation")
        if (
            row.get("overseer") != division
            or row.get("verdict") != "approve"
            or (
                (kind, delegation, "") not in delegated
                and (kind, delegation, target) not in delegated
            )
            or delegation not in evidence
            or not _valid_target(kind, target)
        ):
            continue
        scope = f"{kind}:{target}"
        decision = decisions.get(_text(row, "decision"))
        opinion = evidence.get(_text(row, "expert_opinion"))
        if _supports(decision, repo, scope, "decision") and _supports(
            opinion, repo, scope, "info"
        ):
            grants.add(f"{scope}={division}")
    return grants


def _grants(repo: Path) -> set[str]:
    try:
        records = divisions.read_json_list(
            divisions.state_path() / "sprawl-approvals.json"
        )
        candidates = [row for row in records if row.get("repo") == str(repo)]
        if not candidates:
            return set()
        division = divisions_match.resolve_division(repo, divisions.load_divisions())
        if division.standalone or _ID.fullmatch(division.name) is None:
            return set()
        return _verified_grants(candidates, repo, division.name)
    except UnicodeError:
        return set()


def has_grant(repo: Path, scope: str, division: str) -> bool:
    """Check the recorded remit, expert evidence and lead decision for one scope."""
    return f"{scope}={division}" in _grants(repo.resolve())


def env_pairs(repo: Path, checkout: Path) -> tuple[tuple[str, str], ...]:
    """Export grants from the verified decision store for this managed checkout."""
    grants = _grants(repo.resolve())
    if not grants:
        return ()
    return (
        (CONTEXT_ENV, "\n".join(sorted(grants))),
        (ROOT_ENV, str(checkout.resolve())),
    )


def check_env(repo: Path, checkout: Path) -> dict[str, str]:
    """Recompute Sprawl context when Agent Ops runs a check itself."""
    env = os.environ.copy()
    env.pop(CONTEXT_ENV, None)
    env.pop(ROOT_ENV, None)
    env.update(env_pairs(repo, checkout))
    return env

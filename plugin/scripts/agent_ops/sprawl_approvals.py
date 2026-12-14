"""Supply verified, checkout-bound Sprawl grants to managed workflows."""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_ops import briefs, divisions, divisions_match
from agent_ops.sprawl_delegations import delegation_refs
from agent_ops.sprawl_exports import charters, sprawl_lines
from agent_ops.sprawl_repo import Charters, module_size
from agent_ops.sprawl_scopes import (
    EXTERNAL_DEP_CHECKS,
    ID,
    MIN_SPLIT_LINES,
    target_problem,
)

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

CONTEXT_ENV = "AGENT_PRACTICE_SPRAWL_APPROVAL_CONTEXT"
ROOT_ENV = "AGENT_PRACTICE_SPRAWL_APPROVAL_ROOT"


@dataclass(frozen=True)
class Evidence:
    """The remit, briefs and Sprawl modules one repository's grants are checked against."""

    repo: Path
    division: str
    delegated: frozenset[tuple[str, str, str]]
    briefs: Mapping[str, briefs.Brief]
    charters: Charters


def _text(row: Mapping[str, object], key: str) -> str:
    value = row.get(key)
    return value if isinstance(value, str) and value.strip() else ""


def evidence_for(repo: Path, division: str) -> Evidence:
    """Load what a grant row for ``division`` in ``repo`` must match."""
    found = {
        brief.id: brief
        for brief in briefs.list_briefs(include_resolved=True, include_archived=True)
    }
    return Evidence(
        repo,
        division,
        frozenset(delegation_refs(repo, division)),
        found,
        charters(repo),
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


def _split_problem(kind: str, target: str, ev: Evidence) -> str:
    if kind != "new-module":
        return ""
    parent, _, child = target.partition("->")
    if parent not in ev.charters or child in ev.charters:
        return ""
    if module_size(ev.repo, ev.charters[parent]) > MIN_SPLIT_LINES:
        return ""
    return (
        f"{parent} is not over {MIN_SPLIT_LINES} lines; "
        f"structural splits require >{MIN_SPLIT_LINES} lines"
    )


def _expert_supports(
    brief: briefs.Brief | None, repo: Path, kind: str, scope: str
) -> bool:
    if not _supports(brief, repo, scope, "info"):
        return False
    return kind != "external-dep" or (
        brief is not None and EXTERNAL_DEP_CHECKS in brief.summary.splitlines()
    )


def row_problem(row: Mapping[str, object], ev: Evidence) -> str:
    """Why one sprawl-approvals.json row grants nothing, or "" when it is verified."""
    kind, target = _text(row, "kind"), _text(row, "target")
    delegation, scope = _text(row, "delegation"), f"{kind}:{target}"
    decision = ev.briefs.get(_text(row, "decision"))
    remit = {(kind, delegation, ""), (kind, delegation, target)} & ev.delegated
    scope_err = target_problem(kind, target, ev.charters) or _split_problem(
        kind, target, ev
    )
    expert_hint = f" and {EXTERNAL_DEP_CHECKS}" if kind == "external-dep" else ""
    checks = (
        (row.get("overseer") == ev.division, f"overseer is not {ev.division}"),
        (row.get("verdict") == "approve", "verdict is not approve"),
        (bool(remit), f"{scope} is outside the {ev.division} [[sprawl_delegations]]"),
        (delegation in ev.briefs, f"delegation {delegation!r} is not a recorded brief"),
        (not scope_err, scope_err),
        (
            decision is not None
            and decision.division == ev.division
            and _supports(decision, ev.repo, scope, "decision"),
            f"decision must be a {ev.division} decision brief for {ev.repo} with the line {scope}",
        ),
        (
            _expert_supports(
                ev.briefs.get(_text(row, "expert_opinion")), ev.repo, kind, scope
            ),
            f"expert opinion must be an info brief for {ev.repo} with the line {scope}{expert_hint}",
        ),
    )
    return next((message for ok, message in checks if not ok), "")


def _verified_grants(
    records: Sequence[Mapping[str, object]], repo: Path, division: str
) -> set[str]:
    ev = evidence_for(repo, division)
    if not ev.delegated:
        return set()
    return {
        f"{_text(row, 'kind')}:{_text(row, 'target')}={division}"
        for row in records
        if not row_problem(row, ev)
    }


def _grants(repo: Path) -> set[str]:
    try:
        records = divisions.read_json_list(
            divisions.state_path() / "sprawl-approvals.json"
        )
        candidates = [row for row in records if row.get("repo") == str(repo)]
        if not candidates:
            return set()
        division = divisions_match.resolve_division(repo, divisions.load_divisions())
        if division.standalone or ID.fullmatch(division.name) is None:
            return set()
        return _verified_grants(candidates, repo, division.name)
    except UnicodeError:
        return set()


def has_grant(repo: Path, scope: str, division: str) -> bool:
    """Check the recorded remit, expert evidence and lead decision for one scope."""
    return f"{scope}={division}" in _grants(repo.resolve())


def env_pairs(
    repo: Path, checkout: Path, *, remote: bool = False
) -> tuple[tuple[str, str], ...]:
    """Evaluate grants locally and bind them to the worker's checkout."""
    main = repo.resolve()
    # Offload starts from the source checkout. Its destination exists on the other host.
    tree = main if remote else checkout.resolve()
    lines = {
        line for grant in _grants(main) for line in sprawl_lines(grant, main, tree)
    }
    if not lines:
        return ()
    return (
        (CONTEXT_ENV, "\n".join(sorted(lines))),
        (ROOT_ENV, str(checkout if remote else tree)),
    )


def check_env(repo: Path, checkout: Path) -> dict[str, str]:
    """Recompute Sprawl context when Agent Ops runs a check itself."""
    env = os.environ.copy()
    env.pop(CONTEXT_ENV, None)
    env.pop(ROOT_ENV, None)
    env.update(env_pairs(repo, checkout))
    return env

"""Supply verified, checkout-bound Sprawl grants to managed workflows."""

from __future__ import annotations

import os
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import briefs, divisions, divisions_match
from agent_ops.sprawl_delegations import delegation_refs
from agent_ops.sprawl_exports import grant_lines
from agent_ops.sprawl_repo import charters
from agent_ops.sprawl_scopes import (
    EXTERNAL_DEP_CHECKS,
    ID,
    target_problem,
)

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping, Sequence

    from agent_ops.sprawl_repo import Charters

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
    granted_new: frozenset[str] = frozenset()


def _text(row: Mapping[str, object], key: str) -> str:
    value = row.get(key)
    return value if isinstance(value, str) and value.strip() else ""


def evidence_for(repo: Path, division: str) -> Evidence:
    """Load what a grant row for ``division`` in ``repo`` must match."""
    all_b = briefs.list_briefs(include_resolved=True, include_archived=True)
    ev = Evidence(
        repo,
        division,
        frozenset(delegation_refs(repo, division)),
        {b.id: b for b in all_b},
        charters(repo),
    )
    rows = divisions.read_json_list(divisions.state_path() / "sprawl-approvals.json")
    # An edge may target a module this division already granted as new-module.
    new = {
        _text(row, "target")
        for row in rows
        if (row.get("repo"), row.get("kind")) == (str(repo), "new-module")
        if "->" not in _text(row, "target") and not row_problem(row, ev)
    }
    return replace(ev, granted_new=frozenset(new))


def _supports(
    brief: briefs.Brief | None,
    repo: Path,
    scope: str,
    kind: briefs.Severity,
    extra: str = "",
) -> bool:
    if brief is None or brief.severity != kind or brief.repo != str(repo):
        return False
    lines = brief.summary.splitlines()
    return scope in lines and (not extra or extra in lines)


def row_problem(row: Mapping[str, object], ev: Evidence) -> str:
    """Why one sprawl-approvals.json row grants nothing, or "" when it is verified."""
    kind, target = _text(row, "kind"), _text(row, "target")
    delegation, scope = _text(row, "delegation"), f"{kind}:{target}"
    decision = ev.briefs.get(_text(row, "decision"))
    expert = ev.briefs.get(_text(row, "expert_opinion"))
    remit = {(kind, delegation, ""), (kind, delegation, target)} & ev.delegated
    dest = (
        {target.rpartition("->")[2]} & ev.granted_new if kind == "edge" else set[str]()
    )
    scope_err = target_problem(kind, target, {*ev.charters, *dest})
    extra = EXTERNAL_DEP_CHECKS if kind == "external-dep" else ""
    hint = f" and {extra}" if extra else ""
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
            _supports(expert, ev.repo, scope, "info", extra),
            f"expert opinion must be an info brief for {ev.repo} with the line {scope}{hint}",
        ),
    )
    return next((message for ok, message in checks if not ok), "")


def _verified_rows(
    records: Sequence[Mapping[str, object]], repo: Path
) -> tuple[str, list[Mapping[str, object]]]:
    if not (candidates := [row for row in records if row.get("repo") == str(repo)]):
        return "", []
    division = divisions_match.resolve_division(repo, divisions.load_divisions())
    if division.standalone or ID.fullmatch(division.name) is None:
        return "", []
    try:
        ev = evidence_for(repo, division.name)
    except UnicodeError:
        return "", []
    return (
        (division.name, [row for row in candidates if not row_problem(row, ev)])
        if ev.delegated
        else ("", [])
    )


def _grants(repo: Path) -> set[str]:
    records = divisions.read_json_list(divisions.state_path() / "sprawl-approvals.json")
    division, verified = _verified_rows(records, repo)
    return {f"{_text(r, 'kind')}:{_text(r, 'target')}={division}" for r in verified}


def granted_decisions(brief_ids: Collection[str]) -> set[str]:
    """Return decision brief IDs backed by a verified Sprawl approval."""
    if not brief_ids:
        return set()
    records = divisions.read_json_list(divisions.state_path() / "sprawl-approvals.json")
    repos = {
        Path(raw)
        for r in records
        if _text(r, "decision") in brief_ids and (raw := _text(r, "repo"))
    }
    approved: set[str] = set()
    for path in (p for p in repos if p.is_absolute()):
        _, verified = _verified_rows(records, path.resolve())
        approved.update(_text(r, "decision") for r in verified)
    return approved & set(brief_ids)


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
    lines = grant_lines(_grants(main), main, tree)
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

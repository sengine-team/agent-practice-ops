"""Sprawl evidence."""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from agent_ops import (
    briefs,
    divisions,
    divisions_match,
    sprawl_exact,
    sprawl_repo_config,
)
from agent_ops.sprawl_delegations import delegation_refs
from agent_ops.sprawl_digests import expert_extra
from agent_ops.sprawl_repo import charters
from agent_ops.sprawl_scopes import (
    ID,
    target_problem,
)

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

    from agent_ops.sprawl_repo import Charters


@dataclass(frozen=True)
class Evidence:
    """The remit, briefs and Sprawl modules one repository's grants are checked against."""

    repo: Path
    division: str
    delegated: frozenset[tuple[str, str, str]]
    briefs: Mapping[str, briefs.Brief]
    charters: Charters
    granted_new: frozenset[str] = frozenset()


def text(row: Mapping[str, object], key: str) -> str:
    value = row.get(key)
    return value if isinstance(value, str) and value.strip() else ""


def evidence_for(repo: Path, division: str) -> Evidence:
    """Load what a grant row for ``division`` in ``repo`` must match."""
    config = sprawl_repo_config.checkout_config(repo)
    all_b = briefs.list_briefs(include_resolved=True, include_archived=True)
    ev = Evidence(
        repo,
        division,
        frozenset(delegation_refs(repo, division)),
        {b.id: b for b in all_b},
        charters(config.parent if config else repo),
    )
    rows = divisions.read_json_list(divisions.state_path() / "sprawl-approvals.json")
    # An edge may start or end at a module this division already granted as new-module.
    new = {
        text(row, "target").rpartition("->")[2]
        for row in rows
        if (row.get("repo"), row.get("kind")) == (str(repo), "new-module")
        if not row_problem(row, ev)
    }
    return replace(ev, granted_new=frozenset(new))


def _mismatch(
    brief: briefs.Brief | None,
    *,
    repo: Path,
    division: str,
    kind: briefs.Severity,
    lines: tuple[str, ...],
) -> str:
    """What stops ``brief`` backing a grant, or ``""``. ``division=""`` is any."""
    if brief is None:
        return "no such brief"
    if brief.severity != kind:
        return f"{brief.id} has severity {brief.severity}, needs {kind} (brief add --severity {kind})"
    if division and brief.division != division:
        return f"{brief.id} belongs to division {brief.division}, needs {division}"
    if brief.repo != str(repo):
        return f"{brief.id} names repo {brief.repo or '(none)'}, needs {repo}"
    have = brief.summary.splitlines()
    missing = next((line for line in lines if line and line not in have), "")
    return f"{brief.id} lacks the line {missing}" if missing else ""


def row_problem(row: Mapping[str, object], ev: Evidence) -> str:
    """Why one sprawl-approvals.json row grants nothing, or "" when it is verified."""
    kind, target = text(row, "kind"), text(row, "target")
    delegation, scope = text(row, "delegation"), f"{kind}:{target}"
    decision = ev.briefs.get(text(row, "decision"))
    expert = ev.briefs.get(text(row, "expert_opinion"))
    remit = {(kind, delegation, ""), (kind, delegation, target)} & ev.delegated
    ends = set(target.split("->")) & ev.granted_new if kind == "edge" else set[str]()
    scope_err = target_problem(kind, target, {*ev.charters, *ends})
    if kind == "exact":
        scope_err = ""  # The parent charter defines the original modules.
        if (
            row.get("repo") != str(ev.repo)
            or decision is None
            or expert is None
            or expert.division != ev.division
        ):
            return "exact grant needs the owning division's decision and expert briefs"
        scope, issue = sprawl_exact.checked_line(row, ev.repo, decision.summary)
        if issue:
            return issue
    extra, owner_note = expert_extra(kind, target)
    source = f"source-commit={row['source_commit']}" if "source_commit" in row else ""
    bad_decision = _mismatch(
        decision,
        repo=ev.repo,
        division=ev.division,
        kind="decision",
        lines=(scope, source),
    )
    bad_expert = _mismatch(
        expert, repo=ev.repo, division="", kind="info", lines=(scope, extra, source)
    )
    checks = (
        (row.get("overseer") == ev.division, f"overseer is not {ev.division}"),
        (row.get("verdict") == "approve", "verdict is not approve"),
        (bool(remit), f"{scope} is outside the {ev.division} [[sprawl_delegations]]"),
        (delegation in ev.briefs, f"delegation {delegation!r} is not a recorded brief"),
        (not scope_err, scope_err),
        (not bad_decision, f"decision brief: {bad_decision}"),
        (not bad_expert, f"expert opinion: {bad_expert}{owner_note}"),
    )
    return next((message for ok, message in checks if not ok), "")


def verified_rows(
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

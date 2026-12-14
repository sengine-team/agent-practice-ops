"""``agent-ops decisions sprawl-grant``: verify and record one division Sprawl grant."""

from __future__ import annotations

import os
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from agent_ops import divisions, divisions_match, sprawl_approvals
from agent_ops.sprawl_delegations import KINDS
from agent_ops.sprawl_exports import sprawl_lines
from agent_ops.sprawl_scopes import ID

if TYPE_CHECKING:
    import argparse


class _Subcommands(Protocol):
    def add_parser(self, name: str, *, help: str) -> argparse.ArgumentParser: ...


def register(sub: _Subcommands) -> None:
    grant = sub.add_parser(
        "sprawl-grant", help="verify and record a lead's Sprawl grant"
    )
    _ = grant.add_argument("--kind", required=True, choices=sorted(KINDS))
    _ = grant.add_argument(
        "--target",
        required=True,
        help=(
            "plan path, module, module.<name>.budget_lines-><N>, <from>-><to>, "
            "<parent>-><child>, <module>-><cap|pkg>, or guardrails.max_accepted-><N>"
        ),
    )
    _ = grant.add_argument("--decision", required=True, metavar="BRIEF")
    _ = grant.add_argument("--expert", required=True, metavar="BRIEF")
    _ = grant.add_argument("--repo", default=".", help="main checkout (default: cwd)")


def _refuse(message: str) -> str:
    msg = f"refused: {message}"
    raise ValueError(msg)


def grant(kind: str, target: str, briefs: tuple[str, str], repo: Path) -> str:
    """Check one grant exactly as exports will, then record it once."""
    if (reason := divisions.require_orchestrator(os.environ)) is not None:
        return _refuse(f"{reason}; the owning lead or General Staff records grants")
    repo = repo.resolve()
    division = divisions_match.resolve_division(repo, divisions.load_divisions())
    if (
        division.standalone
        or ID.fullmatch(division.name) is None
        or not (repo / ".git").is_dir()
    ):
        return _refuse(f"{repo} is not the main checkout of a division repository")
    ev = sprawl_approvals.evidence_for(repo, division.name)
    if kind == "new-module" and target.partition("->")[2] in ev.charters:
        return _refuse(
            f"{target.partition('->')[2]} already exists in agent-practice-sprawl.toml"
        )
    delegation = next(
        (
            ref
            for k, ref, t in sorted(ev.delegated)
            if k == kind and t in {"", target} and ref in ev.briefs
        ),
        "",
    )
    row: dict[str, object] = {
        "repo": str(repo),
        "overseer": division.name,
        "kind": kind,
        "target": target,
        "verdict": "approve",
        "decision": briefs[0],
        "delegation": delegation,
        "expert_opinion": briefs[1],
    }
    if problem := sprawl_approvals.row_problem(row, ev):
        return _refuse(problem)
    path = divisions.state_path() / "sprawl-approvals.json"
    with divisions.file_lock(path):
        rows = divisions.read_json_list(path)
        if row not in rows:
            divisions.write_json_list(path, [*rows, row])
    scope = f"{kind}:{target}={division.name}"
    lines = sprawl_lines(scope, repo, repo)
    return "\n".join([f"granted {scope}", *(f"exports {line}" for line in lines)])


def cmd_args(args: argparse.Namespace) -> str:
    """Run ``decisions sprawl-grant``; raise ValueError when it refuses."""
    kind, target, decision, expert, repo = (
        str(getattr(args, name, ""))
        for name in ("kind", "target", "decision", "expert", "repo")
    )
    return grant(kind, target, (decision, expert), Path(repo))

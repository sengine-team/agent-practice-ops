"""``agent-ops decisions sprawl-grant``: verify and record one division Sprawl grant."""

from __future__ import annotations

import os
from pathlib import Path
from typing import TYPE_CHECKING, Protocol, TypedDict, Unpack

from agent_ops import (
    divisions,
    divisions_match,
    sprawl_approvals,
    sprawl_exact,
    sprawl_inert,
)
from agent_ops.projects_root import main_checkout
from agent_ops.sprawl_api import run_strict_check
from agent_ops.sprawl_delegations import KINDS
from agent_ops.sprawl_repo_config import checkout_config
from agent_ops.sprawl_scopes import ID

if TYPE_CHECKING:
    import argparse
    from typing import Never


class _Subcommands(Protocol):
    def add_parser(self, name: str, *, help: str) -> argparse.ArgumentParser: ...


def register(sub: _Subcommands) -> None:
    _ = sub.add_parser(
        "sprawl-check",
        help="recompute verified approvals and run a strict check in this worker checkout",
    )
    grant = sub.add_parser(
        "sprawl-grant", help="verify and record a lead's Sprawl grant"
    )
    _ = grant.add_argument("--kind", required=True, choices=sorted(KINDS))
    _ = grant.add_argument(
        "--target",
        required=True,
        help=(
            "plan path, module, module.<name>.budget_lines-><N>, <digest>, <from>-><to>, "
            "<module>, <parent>-><child>, <module>-><cap|pkg>, or guardrails.max_accepted-><N>"
        ),
    )
    _ = grant.add_argument(
        "--parent", default="", help="exact grant parent commit (full Git ID)"
    )
    _ = grant.add_argument(
        "--review-by",
        default="",
        help="exact grant deadline YYYY-MM-DD, at most 90 days out",
    )
    _ = grant.add_argument(
        "--importer",
        action="append",
        default=[],
        help="repeat for each exact file relative to the charter",
    )
    _ = grant.add_argument("--decision", required=True, metavar="BRIEF")
    _ = grant.add_argument("--expert", required=True, metavar="BRIEF")
    _ = grant.add_argument("--repo", default=".", help="main checkout (default: cwd)")


def _refuse(message: str) -> Never:
    msg = f"refused: {message}"
    raise ValueError(msg)


def _delegation(ev: sprawl_approvals.Evidence, kind: str, target: str) -> str:
    return next(
        (
            ref
            for k, ref, t in sorted(ev.delegated)
            if k == kind and t in {"", target} and ref in ev.briefs
        ),
        "",
    )


class _ExactTerms(TypedDict, total=False):
    parent: str
    review_by: str
    importers: tuple[str, ...]


def _record_grant(row: dict[str, object]) -> None:
    path = divisions.state_path() / "sprawl-approvals.json"
    with divisions.file_lock(path):
        rows = divisions.read_json_list(path)
        if row not in rows:
            divisions.write_json_list(path, [*rows, row])


def grant(
    kind: str,
    target: str,
    briefs: tuple[str, str],
    repo: Path,
    **terms: Unpack[_ExactTerms],
) -> str:
    """Check one grant exactly as exports will, then record it once."""
    if unknown := terms.keys() - _ExactTerms.__annotations__.keys():
        raise TypeError(f"Unexpected grant terms: {sorted(unknown)}")
    if (reason := divisions.require_orchestrator(os.environ)) is not None:
        _refuse(f"{reason}; the owning lead or General Staff records grants")
    repo = repo.resolve()
    division = divisions_match.resolve_division(repo, divisions.load_divisions())
    if (
        division.standalone
        or ID.fullmatch(division.name) is None
        or not (repo / ".git").is_dir()
    ):
        _refuse(f"{repo} is not the main checkout of a division repository")
    ev = sprawl_approvals.evidence_for(repo, division.name)
    new_mod = target.rpartition("->")[2]
    if kind == "new-module" and new_mod in ev.charters:
        _refuse(f"{new_mod} already exists in agent-practice-sprawl.toml")
    row: dict[str, object] = {
        "repo": str(repo),
        "overseer": division.name,
        "kind": kind,
        "target": target,
        "verdict": "approve",
        "decision": briefs[0],
        "delegation": _delegation(ev, kind, target),
        "expert_opinion": briefs[1],
    }
    parent, review_by, importers = (
        terms.get("parent", ""),
        terms.get("review_by", ""),
        terms.get("importers", ()),
    )
    if kind == "exact":
        row.update(sprawl_exact.metadata(repo, parent, importers, review_by))
    elif parent or review_by or importers:
        _refuse("exact terms require --kind exact")
    if problem := sprawl_approvals.row_problem(row, ev):
        _refuse(problem)
    _record_grant(row)
    if kind == "exact":
        return f"granted {sprawl_exact.evidence_line(row)}={division.name}\nRun agent-ops decisions sprawl-check from the worker checkout after editing the charter."
    scope = f"{kind}:{target}={division.name}"
    report = sprawl_inert.grant_report(kind, target, division.name, repo)
    return "\n".join([f"granted {scope}", *report])


def cmd_args(args: argparse.Namespace) -> str:
    """Run ``decisions sprawl-grant``; raise ValueError when it refuses."""
    kind, target, decision, expert, repo = (
        str(getattr(args, name, ""))
        for name in ("kind", "target", "decision", "expert", "repo")
    )
    return grant(
        kind,
        target,
        (decision, expert),
        Path(repo),
        parent=str(args.parent),
        review_by=str(args.review_by),
        importers=tuple(args.importer),
    )


def check() -> str:
    """Run the installed checker against this checkout with fresh scoped approvals."""
    tree = Path.cwd().resolve()
    main = main_checkout(tree)
    if not main or not (config := checkout_config(tree, main=main)):
        return _refuse("run from a Git checkout root with a selected Sprawl charter")
    status = run_strict_check(config.parent, sprawl_approvals.check_env(main, tree))
    notes = sprawl_inert.warnings(main, tree)
    if status:
        _refuse(" ".join([f"Sprawl check failed with status {status}.", *notes]))
    return "\n".join(["Sprawl check passed.", *notes])

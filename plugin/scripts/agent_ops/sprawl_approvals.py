"""Supply verified, checkout-bound Sprawl grants to managed workflows."""

from __future__ import annotations

import os
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import (
    divisions,
    sprawl_exact,
    sprawl_repo_config,
)
from agent_ops.sprawl_exports import grant_lines

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping, Sequence


from agent_ops.sprawl_evidence import Evidence as Evidence
from agent_ops.sprawl_evidence import evidence_for as evidence_for
from agent_ops.sprawl_evidence import row_problem as row_problem
from agent_ops.sprawl_evidence import text as _text
from agent_ops.sprawl_evidence import verified_rows as _verified_rows

CONTEXT_ENV = "AGENT_PRACTICE_SPRAWL_APPROVAL_CONTEXT"
ROOT_ENV = "AGENT_PRACTICE_SPRAWL_APPROVAL_ROOT"


def _grants(repo: Path) -> set[str]:
    records = divisions.read_json_list(divisions.state_path() / "sprawl-approvals.json")
    division, verified = _verified_rows(records, repo)
    return {
        f"{sprawl_exact.evidence_line(r)}={division}"
        if r["kind"] == "exact"
        else f"{_text(r, 'kind')}:{_text(r, 'target')}={division}"
        for r in verified
    }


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


def _with_exact_grants(
    lines: set[str],
    verified: Sequence[Mapping[str, object]],
    division: str,
    main: Path,
    tree: Path,
) -> set[str]:
    for row in verified:
        if row.get("kind") != "exact" or not (
            line := sprawl_exact.exact_keys(row, main, tree)
        ):
            continue
        lines.add(line)
        source, sep, _ = str(row["target"]).partition(".exceptions.")
        if sep:
            prefix = (
                f"limit-weakening:baseline:edges/{source.removeprefix('module.')} -> "
            )
            files = tuple(f" : {p}={division}" for p in sprawl_exact.importers(row))
            lines = {
                s for s in lines if not (s.startswith(prefix) and s.endswith(files))
            }
    return lines


def env_pairs(
    repo: Path, checkout: Path, *, remote: bool = False, checking: bool = False
) -> tuple[tuple[str, str], ...]:
    """Evaluate grants locally and bind them to the worker's checkout."""
    main = repo.resolve()
    # Offload starts from the source checkout. Its destination exists on the other host.
    tree = main if remote else checkout.resolve()
    records = divisions.read_json_list(divisions.state_path() / "sprawl-approvals.json")
    division, verified = _verified_rows(records, main)
    grants = {
        f"{r['kind']}:{r['target']}={division}"
        for r in verified
        if r.get("kind") != "exact"
    }
    selected = sprawl_repo_config.config_path(main)
    relative = selected.parent if selected else Path()
    if (
        relative != Path()
        and sprawl_repo_config.checkout_config(tree, main=main) is None
    ):
        return ()
    lines: set[str] = grant_lines(grants, main / relative, tree / relative)
    if not checking:
        # A session outlives its launch, and Sprawl cannot see a sidecar grant's source change.
        verified = [r for r in verified if "source_commit" not in r]
    if not remote:
        lines = _with_exact_grants(lines, verified, division, main, tree)
    if not lines:
        return ()
    return (
        (CONTEXT_ENV, "\n".join(sorted(lines))),
        (ROOT_ENV, str((checkout if remote else tree) / relative)),
    )


def check_env(repo: Path, checkout: Path) -> dict[str, str]:
    """Recompute Sprawl context when Agent Ops runs a check itself."""
    env = os.environ.copy()
    env.pop(CONTEXT_ENV, None)
    env.pop(ROOT_ENV, None)
    env.update(env_pairs(repo, checkout, checking=True))
    return env

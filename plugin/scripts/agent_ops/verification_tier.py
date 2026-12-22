"""Diff tier classification, scoped recipe resolution, and recipe execution."""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_ops.verification_tier_ast import imported_name_touched
from agent_ops.verification_tier_git import (
    DiffEntry,
    RepoRefs,
    diff_entries,
    resolve_refs,
)
from agent_ops.verification_tier_match import (
    disqualify_reason,
    expand_py,
    is_eligible_doc,
    match_module,
    resolve_selectors,
)
from agent_ops.verification_tier_policy import (
    PolicyError,
    TierPolicy,
    load_policy,
    str_list,
)

if TYPE_CHECKING:
    from pathlib import Path

__all__ = ["PolicyError", "TierDecision", "classify_diff", "render_tier", "run_tier"]


@dataclass(frozen=True)
class TierDecision:
    tier: str
    reason: str
    base: str
    target: str
    candidate: str
    policy_version: int
    recipe_digest: str
    commands: tuple[tuple[str, ...], ...]
    selectors: tuple[str, ...]
    changed_paths: tuple[str, ...]
    docs_paths: tuple[str, ...]


@dataclass(frozen=True)
class _Outcome:
    tier: str
    reason: str
    commands: list[list[str]]
    selectors: list[str]
    changed: list[str]
    docs_paths: list[str]


def _build(refs: RepoRefs, pol: TierPolicy | None, out: _Outcome) -> TierDecision:
    cmds = tuple(tuple(c) for c in out.commands)
    sels = tuple(sorted(set(out.selectors)))
    ver = pol.version if pol else 0
    payload = {
        "commands": [list(c) for c in cmds],
        "policy_hash": pol.policy_hash if pol else "",
        "policy_version": ver,
        "selectors": list(sels),
        "sprawl_hash": pol.sprawl_hash if pol else "",
        "tier": out.tier,
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return TierDecision(
        tier=out.tier,
        reason=out.reason,
        base=refs.base,
        target=refs.target,
        candidate=refs.candidate,
        policy_version=ver,
        recipe_digest=hashlib.sha256(raw).hexdigest()[:16],
        commands=cmds,
        selectors=sels,
        changed_paths=tuple(out.changed),
        docs_paths=tuple(out.docs_paths),
    )


def _full(
    refs: RepoRefs, pol: TierPolicy | None, reason: str, changed: list[str]
) -> TierDecision:
    cmd = pol.full_cmd if pol else ["just", "ci"]
    return _build(refs, pol, _Outcome("full", reason, [cmd], [], changed, []))


def _classify_localized(
    refs: RepoRefs,
    pol: TierPolicy,
    entries: list[DiffEntry],
    other: list[DiffEntry],
    docs_paths: list[str],
) -> TierDecision:
    changed = [e.path for e in entries]
    if len(entries) > pol.max_paths:
        return _full(refs, pol, "too-many-paths", changed)
    if sum(e.added + e.deleted for e in entries) > pol.max_lines:
        return _full(refs, pol, "too-many-lines", changed)
    mod_name, prod_changed, err = match_module(pol, other)
    if mod_name is None:
        return _full(refs, pol, err, changed)
    by_name = {str(m.get("name", "")): m for m in pol.modules}
    mod_paths = set(
        expand_py(refs.repo, refs.target, str_list(by_name[mod_name].get("paths")))
    )
    if any(imported_name_touched(refs, mod_paths, p) for p in prod_changed):
        return _full(refs, pol, "imported-name-changed", changed)
    selectors = resolve_selectors(refs, pol, mod_name)
    if not selectors:
        return _full(refs, pol, "no-mapped-tests", changed)
    commands = [pol.loc_checks, [*pol.loc_test, *selectors]]
    if docs_paths:
        existing = [e.path for e in entries if e.path in docs_paths and e.status != "D"]
        commands.append([*pol.docs_cmd, *existing])
    return _build(
        refs,
        pol,
        _Outcome(
            "localized",
            f"localized:{mod_name}",
            commands,
            selectors,
            changed,
            docs_paths,
        ),
    )


def classify_diff(
    repo: Path,
    base: str,
    candidate: str,
    target: str | None = None,
    *,
    force_full: bool = False,
) -> TierDecision:
    """Classify a base..candidate diff against target policy and Sprawl config."""
    refs = resolve_refs(repo, base, candidate, target)
    pol = load_policy(repo, refs.target)
    entries = diff_entries(repo, refs.base, refs.candidate)
    changed = [e.path for e in entries]
    if force_full:
        return _full(refs, pol, "batch-recovery", changed)
    if pol is None:
        return _full(refs, None, "no-policy", changed)
    disq = disqualify_reason(entries)
    if disq is not None:
        return _full(refs, pol, disq, changed)
    docs_paths = [e.path for e in entries if is_eligible_doc(pol, e.path)]
    other = [e for e in entries if e.path not in docs_paths]
    if not other:
        existing = [e.path for e in entries if e.status != "D"]
        return _build(
            refs,
            pol,
            _Outcome(
                "docs",
                "docs-only",
                [[*pol.docs_cmd, *existing]],
                [],
                changed,
                docs_paths,
            ),
        )
    return _classify_localized(refs, pol, entries, other, docs_paths)


def render_tier(decision: TierDecision) -> str:
    """Render a TierDecision in the canonical gate-brief summary format."""
    lines = [
        f"Tier: {decision.tier}",
        f"Reason: {decision.reason}",
        f"Base: {decision.base}",
        f"Target: {decision.target}",
        f"Candidate: {decision.candidate}",
        f"Recipe: v{decision.policy_version}:{decision.recipe_digest}",
    ]
    for i, cmd in enumerate(decision.commands):
        prefix = "Commands: " if i == 0 else "          "
        lines.append(f"{prefix}{' '.join(cmd)}")
    return "\n".join(lines) + "\n"


def run_tier(repo: Path, decision: TierDecision) -> int:
    """Execute the resolved recipe commands in repo after wait-for-cpu."""
    wait_cmd = shutil.which("wait-for-cpu")
    if wait_cmd:
        _ = subprocess.run([wait_cmd], check=False)
    for cmd in decision.commands:
        res = subprocess.run(list(cmd), cwd=str(repo), check=False)
        if res.returncode != 0:
            return res.returncode
    return 0

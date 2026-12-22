"""Module matching and pytest selector resolution for tiered verification."""

from __future__ import annotations

from typing import TYPE_CHECKING

from agent_ops.verification_tier_git import DiffEntry, RepoRefs, run_git
from agent_ops.verification_tier_policy import (
    POLICY_TRIGGERS,
    TierPolicy,
    glob_match,
    str_list,
)

if TYPE_CHECKING:
    from pathlib import Path


def expand_py(repo: Path, target: str, patterns: list[str]) -> list[str]:
    if not patterns:
        return []
    tree = run_git(repo, ("ls-tree", "-r", "--name-only", target)).stdout.splitlines()
    return sorted({p for p in tree if p.endswith(".py") and glob_match(p, patterns)})


def _owners_for_path(pol: TierPolicy, path: str) -> tuple[set[str], bool]:
    owners: set[str] = set()
    is_prod = False
    for m in pol.modules:
        name = str(m.get("name", ""))
        if name not in pol.eligible_modules:
            continue
        if glob_match(path, str_list(m.get("paths"))):
            owners.add(name)
            is_prod = True
        elif glob_match(path, str_list(m.get("tests"))) or glob_match(
            path, str_list(pol.test_associations.get(name))
        ):
            owners.add(name)
    return owners, is_prod


def match_module(
    pol: TierPolicy, other_entries: list[DiffEntry]
) -> tuple[str | None, list[str], str]:
    matched_mods: set[str] = set()
    prod_changed: list[str] = []
    for e in other_entries:
        if not e.path.endswith(".py"):
            return None, [], "non-python-change"
        owners, is_prod = _owners_for_path(pol, e.path)
        if len(owners) != 1:
            return None, [], "unmapped-or-ambiguous"
        matched_mods.update(owners)
        if is_prod:
            prod_changed.append(e.path)
    if len(matched_mods) != 1:
        return None, [], "cross-module"
    return next(iter(matched_mods)), prod_changed, ""


def resolve_selectors(refs: RepoRefs, pol: TierPolicy, mod_name: str) -> list[str]:
    by_name = {str(m.get("name", "")): m for m in pol.modules}
    mod = by_name[mod_name]
    patterns = list(str_list(mod.get("tests")))
    patterns.extend(str_list(pol.test_associations.get(mod_name)))
    for consumer_name in str_list(mod.get("consumers")):
        consumer = by_name.get(consumer_name)
        if consumer:
            patterns.extend(str_list(consumer.get("tests")))
    return expand_py(refs.repo, refs.target, patterns)


def disqualify_reason(entries: list[DiffEntry]) -> str | None:
    if not entries:
        return "empty-diff"
    for e in entries:
        if e.path in POLICY_TRIGGERS:
            return "policy-changed"
        if e.binary:
            return "binary-file"
        if e.old_mode in {"120000", "160000"} or e.new_mode in {"120000", "160000"}:
            return "special-mode"
        if e.new_mode == "100755" or (
            e.old_mode == "100755" and e.new_mode not in {"000000", "100755"}
        ):
            return "executable-mode"
    return None


def is_eligible_doc(pol: TierPolicy, path: str) -> bool:
    return (
        path.endswith(".md")
        and glob_match(path, pol.docs_allow)
        and not glob_match(path, pol.docs_exclude)
    )

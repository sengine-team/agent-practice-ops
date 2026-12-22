"""AST imported-name analysis for tiered verification."""

from __future__ import annotations

import ast
from typing import TYPE_CHECKING

from agent_ops.verification_tier_git import (
    RepoRefs,
    changed_base_lines,
    run_git,
    show_file,
)

if TYPE_CHECKING:
    from pathlib import Path


from agent_ops.verification_tier_imports import imports_in_source as _imports_in_source


def _module_name_for_path(path: str) -> str | None:
    if not path.endswith(".py"):
        return None
    norm = path.removeprefix("plugin/scripts/").removesuffix(".py")
    return norm.removesuffix("/__init__").replace("/", ".")


def _imported_names(
    repo: Path, target: str, mod_paths: set[str], target_py: str
) -> set[str]:
    mod_name = _module_name_for_path(target_py)
    if not mod_name:
        return set()
    short = mod_name.rsplit(".", 1)[-1]
    parent = mod_name.rsplit(".", 1)[0] if "." in mod_name else ""
    if not short.isascii():
        return {"*"}
    # Search the pinned tree in Git before spawning readers and parsing ASTs.
    # An import of this module must mention its short name.
    matches = run_git(
        repo,
        (
            "grep",
            "--threads=1",
            "-a",
            "-F",
            "-l",
            "-z",
            "-e",
            short,
            target,
            "--",
            "*.py",
        ),
    )
    if matches.returncode not in (0, 1):
        return {"*"}
    tree = (
        name.removeprefix(target + ":") for name in matches.stdout.split("\0") if name
    )
    names: set[str] = set()
    for rel in tree:
        if rel.endswith(".py") and rel not in mod_paths:
            src = show_file(repo, target, rel)
            if src is None:
                return {"*"}
            names.update(_imports_in_source(src, mod_name, short, parent))
            if "*" in names:
                break
    return names


def _top_level_ranges(src: str) -> dict[str, tuple[int, int]]:
    try:
        parsed = ast.parse(src)
    except SyntaxError:
        return {}
    ranges: dict[str, tuple[int, int]] = {}
    for node in parsed.body:
        end = getattr(node, "end_lineno", node.lineno) or node.lineno
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            ranges[node.name] = (node.lineno, end)
        elif isinstance(node, ast.Assign):
            for tgt in node.targets:
                if isinstance(tgt, ast.Name):
                    ranges[tgt.id] = (node.lineno, end)
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            ranges[node.target.id] = (node.lineno, end)
    return ranges


def imported_name_touched(refs: RepoRefs, mod_paths: set[str], path: str) -> bool:
    """Return True if a diff in path touches a name imported by another module."""
    imported = _imported_names(refs.repo, refs.target, mod_paths, path)
    if not imported:
        return False
    if "*" in imported:
        return True
    base_src = show_file(refs.repo, refs.base, path)
    if base_src is None:
        return False
    cand_src = show_file(refs.repo, refs.candidate, path)
    base_ranges = _top_level_ranges(base_src)
    cand_ranges = _top_level_ranges(cand_src) if cand_src is not None else {}
    spans = changed_base_lines(refs, path)
    for name in imported:
        bounds = base_ranges.get(name)
        if name not in cand_ranges or (
            bounds
            and any(s_lo <= bounds[1] and s_hi >= bounds[0] for s_lo, s_hi in spans)
        ):
            return True
    return False

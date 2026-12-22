"""Verify the evidence and the checkout for a single exact Sprawl change."""

from __future__ import annotations

import ast
import datetime
import hashlib
import re
import tomllib
from typing import TYPE_CHECKING

from agent_ops.sprawl_exact_terms import CHILD as _CHILD
from agent_ops.sprawl_exact_terms import EXCEPTION as _EXCEPTION
from agent_ops.sprawl_exact_terms import Row as Row
from agent_ops.sprawl_exact_terms import Table as Table
from agent_ops.sprawl_exact_terms import importers as importers
from agent_ops.sprawl_exact_terms import matches as _matches
from agent_ops.sprawl_exact_terms import metadata as metadata
from agent_ops.sprawl_exact_terms import module_index as _modules
from agent_ops.sprawl_exact_terms import parent_charter as _parent
from agent_ops.sprawl_exact_terms import parse_day as _day
from agent_ops.sprawl_exact_terms import require as _require
from agent_ops.sprawl_exact_terms import require_source as _source
from agent_ops.sprawl_exact_terms import require_table as _table
from agent_ops.sprawl_exact_terms import require_tables as _tables
from agent_ops.sprawl_exact_terms import run_git_command as _git
from agent_ops.sprawl_exact_terms import source_globs as _source_globs
from agent_ops.sprawl_exact_terms import strings as _strings
from agent_ops.sprawl_exact_terms import target_problem as target_problem
from agent_ops.sprawl_repo_config import locate

if TYPE_CHECKING:
    from pathlib import Path


def evidence_line(row: Row) -> str:
    charter = _table(row["charter"])
    files = ",".join(_strings(row["importers"]))
    return (
        f"exact:{row['target']} parent={row['parent_commit']} charter={charter['path']}@{charter['blob']} "
        f"importers={files} review_by={row['review_by']}"
    )


def checked_line(row: Row, repo: Path, decision: str) -> tuple[str, str]:
    try:
        _ = _parent(row, repo)
        _require(
            any(
                re.fullmatch(
                    r"independent-reviewer=[\w.@-]+ independent-of-lead-and-work=true",
                    line,
                )
                for line in decision.splitlines()
            ),
            "decision needs an independent reviewer attestation",
        )
        return evidence_line(row), ""
    except (KeyError, ValueError, OSError, TypeError) as exc:
        return "", f"invalid exact grant: {exc}"


def _imports(path: Path, name: str) -> bool:
    source = path.read_text(encoding="utf-8")
    if path.suffix not in {".py", ".pyi"}:
        raise ValueError(
            "cannot verify non-Python imports without a language-aware scan"
        )
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            if any(alias.name == name for alias in node.names):
                return True
        elif (
            isinstance(node, ast.ImportFrom)
            and not node.level
            and (
                node.module == name
                or any(f"{node.module}.{a.name}" == name for a in node.names)
            )
        ):
            return True
    return False


def _exception(
    change: tuple[Table, Table],
    target: str,
    root: Path,
    allowed: set[str],
    review: datetime.date,
) -> None:
    before, after = change
    match = _EXCEPTION.fullmatch(target)
    if match is None:
        raise ValueError("invalid exception target")
    module, key = match.groups()
    name = key.removesuffix(".expires")
    old = _modules(before)[module]
    new = _modules(after)[module]
    original = _tables(old.get("exceptions", []))
    current = _tables(new["exceptions"])
    prior = [e for e in original if e.get("import") == name]
    (entry,) = [e for e in current if e.get("import") == name]
    expiry = _day(entry["expires"])
    _require(
        datetime.datetime.now().astimezone().date() <= expiry <= review,
        "expiry outside grant",
    )
    if key == name:
        _require(
            not prior and [e for e in current if e != entry] == original,
            "expected one new exception",
        )
    else:
        (existing,) = prior
        _require(_day(existing["expires"]) < expiry, "expiry not extended")
        existing["expires"] = entry["expires"]
        _require(original == current, "changed existing exception")
    old["exceptions"] = current
    _check_importers(root, old, entry, name, allowed)


def _check_importers(
    root: Path, old: Table, entry: Table, name: str, allowed: set[str]
) -> None:
    files = _files(root, _strings(old["paths"]))
    if "from" in entry:
        _require(
            {p for p in files if _matches(p, [str(entry["from"])])} == allowed,
            "from exceeds grant",
        )
    _require(allowed <= files, "missing importers")
    _require(
        {p for p in files if p.endswith((".py", ".pyi")) and _imports(root / p, name)}
        == allowed,
        "actual Python importers differ or language cannot be verified",
    )


def _files(root: Path, globs: list[str]) -> set[str]:
    hits: set[str] = set()
    inventory = _git(root, "ls-files", "-co", "--exclude-standard", "-z")
    for name in inventory.split("\0"):
        if name and _matches(name, globs) and (root / name).is_file():
            _require((root / name).resolve() == root / name, "symlink in charter")
            hits.add(name)
    return hits


def _growth(before: Table, after: Table, root: Path, allowed: set[str]) -> None:
    old = _table(before.setdefault("growth", {}))
    new = _table(after["growth"])
    orig, updated = _strings(old.get("tests", [])), _strings(new["tests"])
    _require(set(orig) < set(updated), "growth must only add globs")
    _require(
        _files(root, updated) - _files(root, orig) == allowed,
        "growth changes other files",
    )
    old["tests"] = updated


def _carve(
    change: tuple[Table, Table],
    target: str,
    root: Path,
    allowed: set[str],
    tracked: set[str],
) -> None:
    from agent_ops.sprawl_repo import globs_contained

    before, after = change
    match = _CHILD.fullmatch(target)
    if match is None:
        raise ValueError("invalid test carve")
    child = _modules(after)[match[1]]
    _require(
        set(child)
        <= {
            "name",
            "paths",
            "budget_lines",
            "reason",
            "owns",
            "external",
            "capabilities",
            "tests",
            "public",
            "consumers",
            "may_import",
        }
        and not any(
            child.get(k)
            for k in (
                "external",
                "capabilities",
                "may_import",
                "consumers",
                "public",
            )
        ),
        "test carve may not grant other permissions",
    )
    parent = _source_globs(before, target)
    _require(
        globs_contained({"paths": parent, "tests": parent}, child),
        "child globs escape tests",
    )
    _require(
        _files(root, _strings(child["paths"]) + _strings(child.get("tests", [])))
        == allowed
        and allowed <= tracked,
        "child file set differs",
    )
    _require(
        _tables(before["module"])
        == [m for m in _tables(after["module"]) if m != child],
        "unrelated module changes",
    )
    before["module"] = after["module"]


def exact_keys(row: Row, main: Path, tree: Path) -> str:
    """Bind the accepted scope to the candidate charter bytes on this checkout."""
    try:
        before = _parent(row, main)
        found = locate(tree, main)
        if found is None:
            return ""
        state, path, root = found
        _source(row, root)
        parent, target = str(row["parent_commit"]), str(row["target"])
        _ = _git(state, "merge-base", "--is-ancestor", parent, "HEAD")
        head = _table(tomllib.loads(_git(state, "show", f"HEAD:{path}")))
        _require(before == head, "stale parent charter")
        raw = (state / path).read_bytes()
        after = _table(tomllib.loads(raw.decode("utf-8")))
        allowed = set(_strings(row["importers"]))
        if target == "growth.tests":
            _growth(before, after, root, allowed)
        elif _EXCEPTION.fullmatch(target):
            _exception((before, after), target, root, allowed, _day(row["review_by"]))
        else:
            tracked = set(
                _git(root, "ls-tree", "-r", "-z", "--name-only", parent, ".").split(
                    "\0"
                )
            )
            _carve((before, after), target, root, allowed, tracked)
        _require(before == after, "other charter changes")
        digest = hashlib.sha256(raw).hexdigest()
        return f"{evidence_line(row)} candidate={digest}={row['overseer']}"
    except (KeyError, ValueError, OSError, TypeError, SyntaxError, RuntimeError):
        return ""

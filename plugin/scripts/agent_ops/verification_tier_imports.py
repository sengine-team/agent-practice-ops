"""Verification imports."""

from __future__ import annotations

import ast


def _import_from_names(
    node: ast.ImportFrom, mod_name: str, short: str, parent: str
) -> set[str]:
    mod = node.module or ""
    if mod == mod_name or mod.endswith(f".{short}"):
        return {a.name for a in node.names}
    if parent and mod == parent and any(a.name == short for a in node.names):
        return {"*"}
    return set()


def imports_in_source(src: str, mod_name: str, short: str, parent: str) -> set[str]:
    try:
        parsed = ast.parse(src)
    except SyntaxError:
        return set()
    found: set[str] = set()
    for node in ast.walk(parsed):
        if isinstance(node, ast.ImportFrom):
            found.update(_import_from_names(node, mod_name, short, parent))
        elif isinstance(node, ast.Import) and any(
            a.name == mod_name for a in node.names
        ):
            found.add("*")
    return found

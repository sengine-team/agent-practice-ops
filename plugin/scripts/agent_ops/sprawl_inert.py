"""Say why a recorded digest grant exports nothing for a checkout."""

from __future__ import annotations

from pathlib import Path

from agent_ops import divisions
from agent_ops.projects_root import main_checkout
from agent_ops.sprawl_digests import digest_block_reason, is_digest
from agent_ops.sprawl_exports import sprawl_lines
from agent_ops.sprawl_repo import charters
from agent_ops.sprawl_repo_config import checkout_config


def _inert(target: str, main: Path, tree: Path) -> str:
    main_config = checkout_config(main)
    tree_config = checkout_config(tree, main=main)
    if main_config is None or tree_config is None:
        return ""
    roots = main_config.parent, tree_config.parent
    reason = digest_block_reason(roots, (charters(roots[0]), charters(roots[1])))
    if not reason:
        return ""
    return f"WARNING: limit-weakening:{target} exports nothing for {tree}: {reason}."


def _calling_tree(main: Path) -> Path | None:
    """The worker checkout of ``main`` the caller stands in, if any."""
    cwd = Path.cwd().resolve()
    for tree in (cwd, *cwd.parents):
        if (tree / ".git").exists():
            return tree if tree != main and main_checkout(tree) == main else None
    return None


def grant_report(kind: str, target: str, division: str, repo: Path) -> list[str]:
    """What a new grant exports, or why it exports nothing where the caller stands."""
    scope = f"{kind}:{target}={division}"
    checkout = repo
    tree = _calling_tree(repo)
    if kind == "limit-weakening" and is_digest(target) and tree is not None:
        if warning := _inert(target, repo, tree):
            return [warning]
        checkout = tree
    return [f"exports {line}" for line in sprawl_lines(scope, repo, checkout)]


def warnings(main: Path, tree: Path) -> list[str]:
    """One warning for each recorded digest grant that ``tree`` cannot use."""
    rows = divisions.read_json_list(divisions.state_path() / "sprawl-approvals.json")
    targets = {
        str(row.get("target"))
        for row in rows
        if (row.get("repo"), row.get("kind")) == (str(main), "limit-weakening")
    }
    return [
        note
        for target in sorted(targets)
        if is_digest(target) and (note := _inert(target, main, tree))
    ]

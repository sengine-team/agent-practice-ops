"""`plan verify --live --mark`: commit ``status: implemented`` on a new branch."""

from __future__ import annotations

import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

from agent_ops.verification_status import (
    IMPLEMENTED,
    git_out,
    plan_status,
    refusals,
    with_status,
)
from agent_ops.verification_verify import contract_of


@dataclass(frozen=True)
class Marked:
    branch: str
    commit: str


def mark_plan(receipt: dict[str, object]) -> Marked:
    """Commit ``status: implemented`` on a new branch off the origin commit checked."""
    if found := refusals(receipt):
        raise ValueError("; ".join(found))
    root, plan = Path(str(receipt["repo"])), str(receipt["plan"])
    branch = f"agent-ops/plan-mark-{receipt['id']}"
    with tempfile.TemporaryDirectory(prefix="ao-plan-mark-") as scratch:
        tree = Path(scratch) / "tree"
        _ = git_out(
            root,
            "worktree",
            "add",
            "-q",
            "-b",
            branch,
            str(tree),
            str(receipt["origin_sha"]),
        )
        try:
            target = tree / plan
            text = target.read_text(encoding="utf-8")
            if contract_of(text)[1] != receipt.get("contract_sha256"):
                raise ValueError(
                    "the plan's contract on origin differs from the receipt"
                )
            if plan_status(text) == IMPLEMENTED:
                raise ValueError("the plan is already implemented on origin")
            _ = target.write_text(with_status(text, IMPLEMENTED), encoding="utf-8")
            _ = git_out(tree, "add", plan)
            message = f"Mark {plan} implemented\n\nReceipt: {receipt['id']}\n"
            _ = git_out(tree, "commit", "-q", "--no-verify", "-m", message)
            commit = git_out(tree, "rev-parse", "HEAD")
        except BaseException:
            _remove_tree(root, tree)
            _ = subprocess.run(
                ["git", "-C", str(root), "branch", "-D", branch],
                capture_output=True,
                check=False,
            )
            raise
        finally:
            _remove_tree(root, tree)
    return Marked(branch, commit)


def _remove_tree(root: Path, tree: Path) -> None:
    _ = subprocess.run(
        ["git", "-C", str(root), "worktree", "remove", "--force", str(tree)],
        capture_output=True,
        check=False,
    )

"""Plan `implemented` status: `--mark`, the hand-edit lint and nightly re-verify."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

from agent_ops.verification_link_git import common_dir
from agent_ops.verification_receipt import read_receipts, rows_of
from agent_ops.verification_verify import NoContractError, contract_of

IMPLEMENTED = "implemented"
_STATUS = re.compile(r"^status:[ \t]*(\S*)[ \t]*$")


def _frontmatter(lines: list[str]) -> range | None:
    if not lines or lines[0].rstrip() != "---":
        return None
    end = next((i for i in range(1, len(lines)) if lines[i].rstrip() == "---"), None)
    return None if end is None else range(1, end)


def plan_status(text: str) -> str | None:
    """The plan's frontmatter ``status``, or None when it has none."""
    lines = text.splitlines()
    for index in _frontmatter(lines) or ():
        if match := _STATUS.match(lines[index]):
            return match[1]
    return None


def with_status(text: str, status: str) -> str:
    """Return the plan text with its frontmatter ``status`` set; nothing else changes."""
    lines = text.splitlines(keepends=True)
    span = _frontmatter([line.rstrip("\n") for line in lines])
    if span is None:
        raise ValueError("plan has no YAML frontmatter to carry a status")
    for index in span:
        if _STATUS.match(lines[index].rstrip("\n")):
            lines[index] = f"status: {status}\n"
            return "".join(lines)
    lines.insert(span.stop, f"status: {status}\n")
    return "".join(lines)


def refusals(receipt: dict[str, object]) -> list[str]:
    """Why this receipt may not mark its plan implemented; empty when it may."""
    found: list[str] = []
    if receipt.get("mode") != "live":
        found.append("only a --live receipt can mark a plan")
    if receipt.get("limited_to"):
        found.append("the run was limited by --unit")
    if receipt.get("on_origin") is not True:
        found.append(f"live commit {receipt.get('commit')} is not on origin")
    rows = rows_of(receipt.get("units"))
    if not rows:
        found.append("the receipt has no units")
    found.extend(
        f"unit {row.get('id')} is {row.get('verdict')}"
        for row in rows
        if row.get("verdict") != "shipped"
    )
    return found


def marking_receipt(repo: Path, plan: str, digest: str) -> dict[str, object] | None:
    """The newest receipt with this contract hash that may mark the plan.

    Receipts match by the repository's shared git dir, so a linked worktree
    finds receipts recorded from the main checkout.
    """
    home = common_dir(repo)
    for receipt in reversed(read_receipts()):
        if (
            receipt.get("plan") == plan
            and receipt.get("contract_sha256") == digest
            and not refusals(receipt)
            and common_dir(Path(str(receipt.get("repo")))) == home
        ):
            return receipt
    return None


def git_out(repo: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=False,
    )
    if done.returncode != 0:
        raise ValueError(f"git {args[0]} failed: {done.stderr.strip()}")
    return done.stdout.strip()


def _root(path: Path) -> Path:
    return Path(
        git_out(path if path.is_dir() else path.parent, "rev-parse", "--show-toplevel")
    )


def lint_status(path: Path) -> str | None:
    """Refuse a hand-set ``implemented`` that no marking receipt backs."""
    text = path.read_text(encoding="utf-8")
    if plan_status(text) != IMPLEMENTED:
        return None
    try:
        digest = contract_of(text)[1]
    except NoContractError:
        return None
    root = _root(path).resolve()
    plan = path.resolve().relative_to(root).as_posix()
    if marking_receipt(root, plan, digest) is None:
        return (
            "status implemented needs a --live receipt with this contract hash "
            "that marked every unit shipped; set it with plan verify --live --mark"
        )
    return None

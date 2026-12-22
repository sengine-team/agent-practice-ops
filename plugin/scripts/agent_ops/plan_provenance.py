"""Bind a regular committed plan blob to the exact bytes approved in this checkout."""

from __future__ import annotations

import hashlib
import re
from typing import TYPE_CHECKING

from agent_ops.gitrun import run_git

if TYPE_CHECKING:
    from pathlib import Path


def revision(repo: Path, ref: str) -> str:
    found = (
        run_git(
            str(repo),
            "--no-replace-objects",
            "rev-parse",
            "--verify",
            "--end-of-options",
            f"{ref}^{{commit}}",
        )
        or ""
    ).strip()
    return found if re.fullmatch(r"(?:[a-f0-9]{40}|[a-f0-9]{64})", found) else ""


def matches(repo: Path, commit: str, plan: str, digest: str) -> bool:
    if not commit or not plan or ".." in plan.split("/") or plan.startswith("/"):
        return False
    text = run_git(
        str(repo),
        "--no-replace-objects",
        "ls-tree",
        "-z",
        commit,
        "--",
        f":(literal){plan}",
    )
    blob = (run_git(str(repo), "hash-object", "--no-filters", "--", plan) or "").strip()
    path = repo / plan
    return bool(
        blob
        and text in {f"{mode} blob {blob}\t{plan}\0" for mode in ("100644", "100755")}
        and path.resolve() == path.absolute()
        and hashlib.sha256(path.read_bytes()).hexdigest() == digest
    )


def capture(repo: Path, plan: str, digest: str) -> str:
    try:
        head = revision(repo, "HEAD")
        return head if matches(repo, head, plan, digest) else ""
    except (OSError, ValueError):
        return ""

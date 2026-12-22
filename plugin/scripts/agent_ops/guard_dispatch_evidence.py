"""Guard dispatch evidence."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path

    from agent_ops.commands import Runner


class EvidenceError(RuntimeError):
    """A store or the cited worktree could not be read."""


def token(item: str) -> str:
    """The bare ID inside a snapshot item such as ``handoff h-1``."""
    return (item.split() or [item])[-1]


def names(text: str, item: str) -> bool:
    """Whether ``text`` names the item's ID as a whole word."""
    pattern = rf"(?<![\w-]){re.escape(token(item))}(?![\w-])"
    return re.search(pattern, text) is not None


def _record_task(text: str, dispatch_id: str) -> str | None:
    from agent_ops.jsontypes import loads_object

    row = loads_object(text)
    if row is None:
        raise EvidenceError(f"Invalid dispatch record {dispatch_id}")
    task = row.get("task")
    if row.get("dispatch_id") == dispatch_id and isinstance(task, str):
        return task
    return None


def task_text(state: Path, dispatch_id: str) -> str:
    """The dispatch's prompt file and launch record, the only places its task lives."""
    if (
        not dispatch_id
        or dispatch_id.startswith(".")
        or any(c in dispatch_id for c in "/\\\0")
    ):
        return ""
    parts: list[str] = []
    for path in (
        state / "prompts" / f"dispatch-{dispatch_id}.md",
        state / "dispatches" / f"{dispatch_id}.json",
    ):
        try:
            text = path.read_text(encoding="utf-8")
            if path.suffix == ".json":
                if (task := _record_task(text, dispatch_id)) is not None:
                    parts.append(task)
            else:
                parts.append(text)
        except FileNotFoundError:
            continue
        except (OSError, UnicodeError) as exc:
            raise EvidenceError(str(exc)) from exc
    return "\n".join(parts)


def changed_files(worktree: Path, base: str, git: Runner) -> set[str]:
    """Files a dispatch worktree changes: committed since base plus uncommitted."""
    prefix = ["-C", str(worktree)]
    diff = git([*prefix, "diff", "--name-only", "-z", "--no-renames", f"{base}...HEAD"])
    status = git([*prefix, "status", "--porcelain", "-z", "--untracked-files=all"])
    if diff.returncode != 0 or status.returncode != 0:
        msg = f"git failed in {worktree}: {(diff.stderr or status.stderr).strip()}"
        raise EvidenceError(msg)
    files = set(diff.stdout.split("\0")) - {""}
    entries = iter(status.stdout.split("\0"))
    for line in entries:
        if not line:
            continue
        files.add(line[3:])
        if "R" in line[:2] or "C" in line[:2]:
            previous = next(entries, "")
            if not previous:
                raise EvidenceError("Incomplete rename in git status")
            files.add(previous)
    return files

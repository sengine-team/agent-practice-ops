"""Guard dispatch evidence."""

from __future__ import annotations

import re
from pathlib import Path
from typing import TYPE_CHECKING, Protocol, cast

if TYPE_CHECKING:
    from collections.abc import Iterable

    from agent_ops.commands import Runner
    from agent_ops.jsontypes import JsonObject


class _DispatchRepo(Protocol):
    @property
    def dispatch_id(self) -> str: ...

    @property
    def repo(self) -> str: ...


class EvidenceError(RuntimeError):
    """A store or the cited worktree could not be read."""


def token(item: str) -> str:
    """The bare ID inside a snapshot item such as ``handoff h-1``."""
    return (item.split() or [item])[-1]


def names(text: str, item: str) -> bool:
    """Whether ``text`` names the item's ID as a whole word."""
    pattern = rf"(?<![\w-]){re.escape(token(item))}(?![\w-])"
    return re.search(pattern, text) is not None


def names_for_dispatch(
    text: str, item: str, records: Iterable[_DispatchRepo], dispatch_id: str
) -> bool:
    """Whether ``text`` names ``item`` directly or repo-relatively for ``dispatch_id``."""
    if names(text, item):
        return True
    tok = token(item)
    for rec in records:
        if rec.dispatch_id != dispatch_id or not rec.repo:
            continue
        prefix = f"{Path(rec.repo).name}/"
        if tok.startswith(prefix) and names(text, tok.removeprefix(prefix)):
            return True
    return False


def _record_plan_units(row: JsonObject) -> list[str]:
    raw = row.get("plan_units")
    if not isinstance(raw, list):
        return []
    repo = row.get("repo")
    repo_name = Path(repo).name if isinstance(repo, str) and repo.strip() else ""
    out: list[str] = []
    for entry in cast("list[object]", raw):
        if not isinstance(entry, list):
            continue
        pair = cast("list[object]", entry)
        if not pair or not isinstance(pair[0], str):
            continue
        plan = pair[0].strip().lstrip("./")
        if not plan:
            continue
        out.append(plan)
        if repo_name and not plan.startswith(f"{repo_name}/"):
            out.append(f"{repo_name}/{plan}")
    return out


def _record_task(text: str, dispatch_id: str) -> str | None:
    from agent_ops.jsontypes import loads_object

    row = loads_object(text)
    if row is None:
        raise EvidenceError(f"Invalid dispatch record {dispatch_id}")
    if row.get("dispatch_id") != dispatch_id:
        return None
    parts: list[str] = []
    task = row.get("task")
    if isinstance(task, str):
        parts.append(task)
    parts.extend(_record_plan_units(row))
    return "\n".join(parts) if parts else None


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

"""Store of stale worktrees being closed, and alerts that are sent once."""

from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass, replace
from typing import TYPE_CHECKING

from agent_ops import clean_archive, divisions
from agent_ops.commands import TIMED_OUT

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence
    from pathlib import Path

    from agent_ops.commands import CommandResult, Runner
    from agent_ops.dispatch_worktree import DispatchWorktree
    from agent_ops.jsontypes import JsonObject

NAME = "clean-stale-kept.json"
FALLBACK = "oversee"


@dataclass(frozen=True)
class Kept:
    """One tree: what was saved, whether to retry, and any notice still unsent."""

    dispatch: str
    ref: str
    saved: clean_archive.WorkState | None
    worktree: str
    branch: str
    retry: bool = False
    told: bool = False
    body: str = ""
    owed: str = ""  # earlier notices that never sent
    closing: bool = False  # the close failed; a later attempt reuses the ref


def _text(row: JsonObject, key: str) -> str:
    value = row.get(key)
    return value if isinstance(value, str) else ""


def _decode(row: JsonObject) -> Kept:
    keys = ("head_ref", "head", "tip", "tree", "status")
    values = [row.get(key) for key in keys]
    texts = [value for value in values if isinstance(value, str)]
    return Kept(
        _text(row, "dispatch"),
        _text(row, "ref"),
        clean_archive.WorkState(*texts) if len(texts) == len(keys) else None,
        _text(row, "worktree"),
        _text(row, "branch"),
        row.get("retry") is True,
        row.get("told") is True,
        _text(row, "body"),
        _text(row, "owed"),
        row.get("closing") is True,
    )


def damaged(state_dir: Path) -> bool:
    """True when the store exists but cannot be read; it is then left alone."""
    try:
        data: object = json.loads((state_dir / NAME).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return False
    except (OSError, ValueError):
        return True
    return not isinstance(data, list)


def load(state_dir: Path) -> dict[str, Kept]:
    rows = divisions.read_json_list(state_dir / NAME)
    return {item.dispatch: item for item in map(_decode, rows) if item.dispatch}


def put(state_dir: Path, dispatch: str, item: Kept | None) -> None:
    path = state_dir / NAME
    with divisions.file_lock(path):
        if damaged(state_dir):
            return
        items = load(state_dir)
        if item is None:
            _ = items.pop(dispatch, None)
        else:
            items[dispatch] = item
        rows = [
            {name: value for name, value in asdict(k).items() if name != "saved"}
            | ({} if k.saved is None else asdict(k.saved))
            for k in items.values()
        ]
        divisions.write_json_list(path, rows)


def alert_once(
    marker: Path, found: Mapping[str, str], notify: Callable[[str, str, str], object]
) -> None:
    """Send each alert once, remembering which are still current."""
    told = {_text(row, "path") for row in divisions.read_json_list(marker)}
    now = {
        key
        for key, body in found.items()
        # The queue drops a repeated key; a later recurrence needs its own.
        if key in told or notify(FALLBACK, f"{key}:{time.time_ns()}", body) is not False
    }
    if now != told:
        with divisions.file_lock(marker):
            divisions.write_json_list(marker, [{"path": key} for key in sorted(now)])


def owing(item: Kept) -> str:
    """Everything the lead has not yet been told about this tree."""
    return " ".join(text for text in (item.owed, item.body) if text)


def begin(
    state_dir: Path,
    rec: DispatchWorktree,
    ref: str,
    saved: clean_archive.WorkState | None,
) -> Kept:
    """Record the tree before its pane closes, so an interruption still reports it."""
    note = f"Work saved at {ref}." if ref else "Nothing needed saving."
    old = load(state_dir).get(rec.dispatch_id)
    if old is not None and (old.ref, old.saved) == (ref, saved):
        # Nothing changed: keep any retry, and carry only what is still unsent.
        told = old.told or (old.retry and not owing(old))
        return replace(old, body="", owed=owing(old), told=told)
    item = Kept(
        rec.dispatch_id,
        ref,
        saved,
        rec.worktree,
        rec.branch,
        told=old is not None and old.retry and not owing(old),
        owed="" if old is None else owing(old),
        body=(
            f"agent-ops clean did not finish closing and removing the stale worker "
            f"for {rec.dispatch_id}. Check {rec.worktree}. {note} "
            f"Repository: {rec.repo}."
        ),
    )
    put(state_dir, item.dispatch, item)
    return item


def prior(item: Kept | None) -> tuple[str, clean_archive.WorkState | None]:
    return ("", None) if item is None else (item.ref, item.saved)


def unclosed(item: Kept, old: Kept | None, *, timed_out: bool) -> Kept | None:
    """What to store after a failed close, which may have acted or saved a new ref."""
    known = {""} if old is None else {"", old.ref}
    return replace(item, closing=True) if timed_out or item.ref not in known else old


class Watched:
    """Pass herdr calls through, noting one that timed out and may have acted."""

    def __init__(self, herdr: Runner) -> None:
        self._herdr: Runner = herdr
        self.timed_out: bool = False

    def __call__(self, args: Sequence[str]) -> CommandResult:
        result = self._herdr(args)
        self.timed_out = self.timed_out or result.returncode == TIMED_OUT
        return result


def alert_damaged(state_dir: Path, notify: Callable[[str, str, str], object]) -> bool:
    """Alert once while the store is unreadable, and say whether it is."""
    path, broken = state_dir / NAME, dict[str, str]()
    if damaged(state_dir):
        broken[f"kept-store-damaged:{path}"] = (
            f"agent-ops clean cannot read {path} (changed {path.stat().st_mtime_ns}). "
            "Until it is repaired, stale panes with a recorded dispatch worktree stay "
            "open and no kept tree is retried; other stale panes still close."
        )
    alert_once(state_dir / "clean-damaged-kept.json", broken, notify)
    return bool(broken)

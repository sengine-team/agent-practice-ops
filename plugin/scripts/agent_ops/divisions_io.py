"""File I/O for division config, briefs, and handoffs."""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import secrets
import tempfile
import tomllib
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops.jsontypes import JsonObject, is_list, loads_object
from agent_ops.state_reads import StateReadError as StateReadError
from agent_ops.state_reads import read_json_list_strict as read_json_list_strict
from agent_ops.state_reads import read_state, sync_directory

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Mapping, Sequence

    from agent_ops.commands import CommandResult, Runner

OVERSEE_DIVISION = "oversee"


def read_divisions_config(source: Path) -> object:
    """Read the configured divisions table, if available."""
    if not source.is_file():
        return None
    try:
        return tomllib.loads(source.read_text(encoding="utf-8")).get("divisions")
    except (OSError, tomllib.TOMLDecodeError):
        return None


@contextlib.contextmanager
def file_lock(path: Path) -> Generator[None]:
    """Acquire an exclusive advisory lock beside ``path`` for read-modify-write."""
    lock_path = path.parent / f"{path.name}.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a+", encoding="utf-8") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def atomic_write(path: Path, text: str) -> None:
    """Write ``text`` atomically via a same-directory temp file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            _ = handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        _ = tmp.replace(path)
        sync_directory(path.parent)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise


def make_id(prefix: str, moment: float) -> str:
    """Build a short UTC timestamped identifier such as ``b-20261209-1340-a1b2``."""
    stamp = datetime.fromtimestamp(moment, tz=UTC).strftime("%Y%m%d-%H%M")
    return f"{prefix}-{stamp}-{secrets.token_hex(2)}"


def read_json_list(path: Path) -> list[JsonObject]:
    """Read a list for display, returning empty on missing or bad JSON.

    A caller that saves the list back uses ``read_json_list_strict``.
    """
    try:
        data = read_state(path, "[]")
    except StateReadError:
        return []
    if not is_list(data):
        return []
    return [raw for raw in data if isinstance(raw, JsonObject)]


def write_json_list(path: Path, items: Sequence[Mapping[str, object]]) -> None:
    """Write a JSON array of objects atomically to ``path``."""
    atomic_write(path, json.dumps(list(items), indent=2) + "\n")


def patch_json_list(
    path: Path, matches: Callable[[JsonObject], bool], fields: Mapping[str, object]
) -> None:
    """Change fields on matching rows under the file's write lock."""
    with file_lock(path):
        rows = read_json_list_strict(path)
        selected = list(filter(matches, rows))
        for row in selected:
            row.update(fields)
        if selected:
            write_json_list(path, rows)


def read_json_lines(path: Path) -> Generator[JsonObject]:
    """Yield JSON objects from an append-only archive."""
    try:
        with path.open(encoding="utf-8") as handle:
            yield from filter(None, map(loads_object, handle))
    except (OSError, UnicodeError):
        return


def is_oversee_workspace(label: str) -> bool:
    """True for ``oversee``, ``<short>:ovr``, and legacy ``oversee-runs`` / ``ovr:*``."""
    return (
        label in (OVERSEE_DIVISION, "oversee-runs")
        or label.endswith(":ovr")
        or label.startswith("ovr:")
    )


def live_agents(herdr: Runner | CommandResult) -> list[JsonObject]:
    reply = herdr(["agent", "list"]) if callable(herdr) else herdr
    return decode_live_agents(reply) or []


def decode_live_agents(reply: CommandResult) -> list[JsonObject] | None:
    """Return the live agent rows, or None when their inventory is unavailable."""
    data = loads_object(reply.stdout) if reply.returncode == 0 else None
    result = data.get("result") if data is not None else None
    rows = result.get("agents") if isinstance(result, JsonObject) else None
    return (
        [row for row in rows if isinstance(row, JsonObject)] if is_list(rows) else None
    )


def live_workspace_label(herdr: Runner, workspace: str) -> object:
    reply = herdr(["workspace", "get", workspace])
    data = loads_object(reply.stdout) if reply.returncode == 0 else None
    result = data.get("result") if data is not None else None
    row = result.get("workspace") if isinstance(result, JsonObject) else None
    if isinstance(row, JsonObject) and row.get("workspace_id") == workspace:
        return row.get("label")
    return None


@dataclass(frozen=True)
class OverseeDesk:
    workspace: str
    tab: str
    pane: str


def oversee_desk(herdr: Runner, agents: Sequence[JsonObject]) -> OverseeDesk | None:
    """Resolve the unique named agent on the canonical Oversee workspace."""
    named = [row for row in agents if row.get("name") == OVERSEE_DIVISION]
    if len(named) != 1:
        return None
    row = named[0]
    workspace, tab, pane = (
        row.get("workspace_id"),
        row.get("tab_id"),
        row.get("pane_id"),
    )
    if not all((workspace, tab, pane)):
        return None
    if (
        not isinstance(workspace, str)
        or not isinstance(tab, str)
        or not isinstance(pane, str)
    ):
        return None
    if live_workspace_label(herdr, workspace) != OVERSEE_DIVISION:
        return None
    return OverseeDesk(workspace, tab, pane)

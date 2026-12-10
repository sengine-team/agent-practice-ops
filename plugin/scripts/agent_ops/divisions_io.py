"""File I/O for division config, briefs, and handoffs."""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import secrets
import tempfile
import tomllib
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops.jsontypes import JsonObject, is_list

if TYPE_CHECKING:
    from collections.abc import Generator, Mapping, Sequence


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
        _ = tmp.replace(path)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise


def make_id(prefix: str, moment: float) -> str:
    """Build a short UTC timestamped identifier such as ``b-20261209-1340-a1b2``."""
    stamp = datetime.fromtimestamp(moment, tz=UTC).strftime("%Y%m%d-%H%M")
    return f"{prefix}-{stamp}-{secrets.token_hex(2)}"


def read_json_list(path: Path) -> list[JsonObject]:
    """Read a JSON array of objects from ``path``, returning empty on missing/bad JSON."""
    if not path.is_file():
        return []
    try:
        data: object = json.loads(
            path.read_text(encoding="utf-8"), object_pairs_hook=JsonObject
        )
    except (OSError, json.JSONDecodeError):
        return []
    if not is_list(data):
        return []
    return [raw for raw in data if isinstance(raw, JsonObject)]


def write_json_list(path: Path, items: Sequence[Mapping[str, object]]) -> None:
    """Write a JSON array of objects atomically to ``path``."""
    atomic_write(path, json.dumps(list(items), indent=2) + "\n")


def is_oversee_workspace(label: str) -> bool:
    """True for ``oversee``, ``<short>:ovr``, and legacy ``oversee-runs`` / ``ovr:*``."""
    return (
        label in ("oversee", "oversee-runs")
        or label.endswith(":ovr")
        or label.startswith("ovr:")
    )

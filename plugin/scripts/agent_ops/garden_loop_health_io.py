"""Shared JSON/JSONL and state-directory helpers for ``garden_loop_health``."""

from __future__ import annotations

import json
import math
import os
from collections import defaultdict
from pathlib import Path
from typing import TYPE_CHECKING, Protocol, TypeGuard

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence

DEFAULT_WINDOW_DAYS = 7


def is_obj(raw: object) -> TypeGuard[dict[str, object]]:
    return isinstance(raw, dict)


def is_seq(raw: object) -> TypeGuard[list[object]]:
    return isinstance(raw, list)


def num(raw: object) -> float | None:
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None
    val = float(raw)
    return val if math.isfinite(val) else None


def resolve_state_dir(state_dir: Path | None) -> Path:
    if state_dir is not None:
        return state_dir
    if env_dir := os.environ.get("AGENT_OPS_STATE_DIR", "").strip():
        return Path(env_dir).expanduser()
    xdg = os.environ.get("XDG_STATE_HOME", "").strip()
    base = Path(xdg).expanduser() if xdg else Path.home() / ".local" / "state"
    return base / "agent-ops"


def parse_object(text: str) -> dict[str, object] | None:
    try:
        value = json.loads(text)
    except json.JSONDecodeError:
        return None
    return value if is_obj(value) else None


def iter_jsonl(path: Path) -> Iterator[dict[str, object]]:
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return
    for raw_line in lines:
        if (parsed := parse_object(raw_line)) is not None:
            yield parsed


def load_json_array(path: Path) -> list[dict[str, object]]:
    try:
        parsed = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return []
    return [row for row in parsed if is_obj(row)] if is_seq(parsed) else []


def worker_inventory(
    state: Path, records: Iterable[Mapping[str, object]], window: tuple[float, float]
) -> dict[str, set[str]]:
    """Inventory dispatches even when completed-turn evidence is missing."""
    subjects: dict[str, set[str]] = defaultdict(set)
    lo, hi = window
    for row in load_json_array(state / "dispatch-worktrees.json"):
        owner, ident, stamp = (
            row.get(key) for key in ("division", "dispatch_id", "created_at")
        )
        if (
            not isinstance(owner, str)
            or not isinstance(ident, str)
            or not isinstance(stamp, (int, float))
        ):
            continue
        if stamp <= hi and (lo <= stamp or row.get("status") in ("active", "conflict")):
            subjects[owner].add(ident)
    for row in records:
        owner, ident = row.get("division"), row.get("dispatch_id")
        if isinstance(owner, str) and isinstance(ident, str):
            subjects[owner].add(ident)
    return subjects


class RecordedRun(Protocol):
    @property
    def id(self) -> str: ...
    @property
    def created(self) -> float: ...
    @property
    def status(self) -> str: ...
    @property
    def units_repo(self) -> str | None: ...
    @property
    def repos(self) -> Sequence[str]: ...


def add_run_subjects(
    subjects: dict[str, set[str]],
    runs: Iterable[RecordedRun],
    window: tuple[float, float],
    owner_for: Callable[[Path], str],
) -> None:
    """Include declared runs active during the reporting window."""
    lo, hi = window
    for run in runs:
        if run.created > hi or (run.created < lo and run.status == "ended"):
            continue
        repo = run.units_repo or next(iter(run.repos), "")
        subjects[owner_for(Path(repo)) if repo else ""].add(run.id)

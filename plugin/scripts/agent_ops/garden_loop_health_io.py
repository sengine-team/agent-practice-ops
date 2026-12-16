"""Shared JSON/JSONL and state-directory helpers for ``garden_loop_health``."""

from __future__ import annotations

import json
import math
import os
from pathlib import Path
from typing import TYPE_CHECKING, TypeGuard

if TYPE_CHECKING:
    from collections.abc import Iterator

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


def iter_jsonl(path: Path) -> Iterator[dict[str, object]]:
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return
    for raw_line in lines:
        try:
            parsed = json.loads(raw_line)
        except json.JSONDecodeError:
            continue
        if is_obj(parsed):
            yield parsed


def load_json_array(path: Path) -> list[dict[str, object]]:
    try:
        parsed = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return []
    return [row for row in parsed if is_obj(row)] if is_seq(parsed) else []

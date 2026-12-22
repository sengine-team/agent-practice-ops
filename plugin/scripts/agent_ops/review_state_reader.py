"""Review state reader."""

from __future__ import annotations

import os
import tomllib
from pathlib import Path
from typing import TYPE_CHECKING, TypeGuard

if TYPE_CHECKING:
    from collections.abc import Mapping


type Row = dict[str, object]


def is_list(v: object) -> TypeGuard[list[object]]:
    return isinstance(v, list)


def num(v: object) -> float | None:
    return float(v) if isinstance(v, int | float) and not isinstance(v, bool) else None


def txt(row: Mapping[str, object], key: str) -> str:
    return v.strip() if isinstance(v := row.get(key), str) else ""


def read_state_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="ignore").strip()
    except OSError:
        return ""


def read_toml(path: Path | None) -> Row:
    x = os.environ.get("XDG_CONFIG_HOME", "").strip()
    p = path or Path(x or "~/.config").expanduser() / "agent-ops/config.toml"
    try:
        return tomllib.loads(read_state_text(p))
    except tomllib.TOMLDecodeError:
        return {}


def state_path(d: Path | None) -> Path:
    s = os.environ.get("AGENT_OPS_STATE_DIR", "").strip()
    x = os.environ.get("XDG_STATE_HOME", "").strip() or "~/.local/state"
    return d or (Path(s) if s else Path(x) / "agent-ops").expanduser()

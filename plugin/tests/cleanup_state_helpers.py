from __future__ import annotations

import os
import time
from typing import TYPE_CHECKING

from agent_ops import (
    paths,
)

if TYPE_CHECKING:
    from pathlib import Path

    import pytest


def age(path: Path, days: float = 40) -> None:
    stamp = time.time() - days * 86400.0
    os.utime(path, (stamp, stamp))


def aged(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    age(path)
    return path


def state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    root = paths.state_dir()
    root.mkdir(parents=True, exist_ok=True)
    return root

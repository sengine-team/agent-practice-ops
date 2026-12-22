"""The repo root pytest config must keep a per-test timeout."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import pytest

ROOT = Path(__file__).parents[2]


def test_root_config_sets_a_positive_timeout(
    request: pytest.FixtureRequest,
) -> None:
    assert Path(request.config.inipath).resolve() == (ROOT / "pyproject.toml").resolve()
    assert 0 < float(request.config.getini("timeout")) <= 600
    assert request.config.pluginmanager.hasplugin("timeout")

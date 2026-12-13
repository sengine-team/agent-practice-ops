"""Pytest plugin: offload hosts pass the peer-ssh master check unless a test checks it."""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _offload_master_up(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    if request.node.get_closest_marker("master_gate") is None:
        monkeypatch.setattr("agent_ops.offload_guard.master_error", lambda *_a: "")

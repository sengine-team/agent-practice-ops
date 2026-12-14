"""Pytest plugin: offload hosts pass peer-ssh master and prompt checks unless marked."""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _offload_master_up(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    if request.node.get_closest_marker("master_gate") is None:
        monkeypatch.setattr("agent_ops.offload_guard.master_error", lambda *_a: "")
    if request.node.get_closest_marker("remote_prompt") is None:
        monkeypatch.setattr("agent_ops.prompts.sync_remote_prompt", lambda *_, **__: "")

"""Stub offload checks unless marked, on hosts that can import the offload stack."""

from __future__ import annotations

from importlib.util import find_spec

import pytest


@pytest.fixture(autouse=True)
def _offload_master_up(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    if find_spec("fcntl") is None:
        return
    if request.node.get_closest_marker("master_gate") is None:
        monkeypatch.setattr("agent_ops.offload_guard.master_error", lambda *_a: "")
    if request.node.get_closest_marker("remote_prompt") is None:
        monkeypatch.setattr("agent_ops.prompts.sync_remote_prompt", lambda *_, **__: "")

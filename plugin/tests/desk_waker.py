from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _no_desk_waker(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("agent_ops.desk_hook._waker", [])

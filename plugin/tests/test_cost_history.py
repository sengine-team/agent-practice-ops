"""Replay repeated journal windows against an isolated 30-day snapshot."""

from __future__ import annotations

import json
import stat
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

from agent_ops import cost_history, telemetry_store
from agent_ops.tick_runner import Result, _line

if TYPE_CHECKING:
    from pathlib import Path

    import pytest


def event(
    now: datetime, cursor: str, step: str = "clean", cpu: int = 20, rss: int = 33
) -> bytes:
    memory = (
        " before_bytes=10 after_bytes=45 sampled_bytes=40 anon_bytes=29 file_bytes=11"
    )
    return json.dumps(
        {
            "__REALTIME_TIMESTAMP": str(int(now.timestamp() * 1000000)),
            "__CURSOR": cursor,
            "MESSAGE": _line(Result(step, "exit", 0, 50, cpu, rss, memory)),
        }
    ).encode()


def test_window_and_repeated_cursor() -> None:
    now = datetime(2026, 12, 21, 12, tzinfo=UTC)
    day = timedelta(days=1)
    first = event(now - 29 * day, "old")
    second = event(now, "private")
    third = event(now, "another", "layout", 30, 100)
    snapshot = cost_history.update(b"", now, [first, second, second, third])
    assert snapshot == cost_history.update(
        json.dumps(snapshot).encode(), now, [first, second, third]
    )
    report = cost_history.ranked(snapshot)
    assert report["cpu_rank"] == ["clean", "layout"]
    assert report["rss_rank"] == ["layout", "clean"]
    newer = cost_history.update(
        json.dumps(snapshot).encode(), now + day, [second, third, b"bad"]
    )
    assert newer["rejected"] == 1
    assert cost_history.ranked(newer)["cpu_rank"] == ["layout", "clean"]
    assert "private" not in json.dumps(snapshot)


def test_atomic_refresh(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    root = tmp_path / "agent-ops/telemetry"
    root.mkdir(mode=0o700, parents=True)
    monkeypatch.setattr(telemetry_store, "_volume", lambda *_: None)
    assert telemetry_store.command("provision") == 0
    rows = [event(datetime.now(UTC), "secret")]
    monkeypatch.setattr(cost_history, "journal", lambda _: iter(rows))
    assert telemetry_store.command("costs") == 0
    first = json.loads(capsys.readouterr().out)
    assert first["sampled_memory_rank"] == ["clean"]
    assert first["totals"]["clean"]["sampled_bytes"] == 40
    assert first["totals"]["clean"]["service_high_bytes"] == 45
    assert first["totals"]["clean"]["anon_bytes"] == 29
    path = root / "tick-days.json"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert b"secret" not in path.read_bytes()
    before = path.stat().st_ino
    assert telemetry_store.command("costs") == 0
    assert path.stat().st_ino == before
    assert list(telemetry_store._frames()) == []

    def fail(_since: int) -> None:
        raise OSError("journal unavailable")

    monkeypatch.setattr(cost_history, "journal", fail)
    assert telemetry_store.command("costs") == 1
    assert path.stat().st_ino == before

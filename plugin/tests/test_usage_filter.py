"""The usage filter is transparent to callers, including when unavailable."""

from __future__ import annotations

import subprocess
from typing import TYPE_CHECKING

from agent_ops import usage_filter
from agent_ops.token_usage_parsers import parse_transcript

if TYPE_CHECKING:
    from pathlib import Path

    import pytest

_RECORD = '{"type":"turn_context","payload":{"model":"fixture"}}\n'


def test_filter_fallback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    path = tmp_path / "rollout-test.jsonl"
    _ = path.write_text(_RECORD)
    assert usage_filter.filtered_text(path, "codex") is None
    monkeypatch.setattr(usage_filter, "_MIN_BYTES", 0)
    assert parse_transcript(path, host="codex").model == "fixture"
    helper = tmp_path / ".local/libexec/agent-ops/ops-usage-filter-v1"
    helper.parent.mkdir(parents=True)
    helper.touch()
    for exc in (
        subprocess.TimeoutExpired("filter", 2),
        subprocess.CalledProcessError(1, "filter"),
    ):

        def fail(*_args: object, error: Exception = exc, **_kwargs: object) -> None:
            raise error

        monkeypatch.setattr(subprocess, "run", fail)
        assert parse_transcript(path, host="codex").model == "fixture"


def test_filter_selection(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(usage_filter, "_MIN_BYTES", 0)
    path = tmp_path / "rollout-test.jsonl"
    _ = path.write_text("{}\n")
    helper = tmp_path / ".local/libexec/agent-ops/ops-usage-filter-v1"
    helper.parent.mkdir(parents=True)
    helper.touch()

    def run(args: list[str], **_kwargs: object) -> subprocess.CompletedProcess[bytes]:
        assert args == [str(helper), "codex"]
        return subprocess.CompletedProcess(args, 0, _RECORD.encode())

    monkeypatch.setattr(subprocess, "run", run)
    assert parse_transcript(path, host="codex").model == "fixture"
    assert usage_filter.filtered_text(path, "claude") is None
    assert usage_filter.filtered_text(path, "grok") is None
    assert usage_filter.filtered_text(path, "") is None

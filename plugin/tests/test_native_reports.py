"""Exercise the two subprocess boundaries without touching installed readers."""

import json
import os
import subprocess
from pathlib import Path

import pytest
from agent_ops import cleanup_events, native_reports, telemetry_store
from agent_ops.telemetry_report import report


@pytest.fixture
def readers(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    monkeypatch.setattr(native_reports, "_MIN_BYTES", 0)
    monkeypatch.setattr(telemetry_store, "_volume", lambda *_: None)
    folder = tmp_path / ".local/libexec/agent-ops"
    folder.mkdir(parents=True)
    for name in ("ops-event-count-v1", "ops-telemetry-v1"):
        (folder / name).touch()
    return tmp_path


@pytest.mark.parametrize("answer", [b"2\n", b"invalid", None])
def test_cleanup_verifies_write(readers, monkeypatch, answer):
    path = readers / "events.jsonl"
    original = b'{"ts":1}\n{"ts":2}\n'
    path.write_bytes(original)

    def scan(args, *, stdin, **kwargs):
        assert stdin.read() == original
        if answer is None:
            raise subprocess.TimeoutExpired("count", 10)
        return subprocess.CompletedProcess(args, 0, answer)

    monkeypatch.setattr(native_reports.subprocess, "run", scan)
    result = cleanup_events.prune_events(path, 2, apply=True)
    if answer == b"2\n":
        assert result.removed == 0
        assert path.read_bytes() == original
    else:
        assert result.removed == 1
        assert path.read_bytes() == b'{"ts":2}\n'


def test_report_retains_segment_boundaries_on_fallback(readers, monkeypatch, capsys):
    (readers / "agent-ops/telemetry").mkdir(mode=0o700, parents=True)
    assert telemetry_store.command("provision") == 0
    active = readers / "agent-ops/telemetry/ops.jsonl"
    active.write_bytes(b"partial")
    assert telemetry_store.command("rotate") == 0
    active.write_bytes(b"other\n")
    calls = []

    def run(args, *, pass_fds, **kwargs):
        calls.append(args)
        assert len(pass_fds) == 2
        assert sorted(Path(arg).read_bytes() for arg in args[1:]) == [
            b"other\n",
            b"partial",
        ]
        for fd in pass_fds:
            os.read(fd, 1024)
        broken = report([])
        broken["groups"] = {"cli/tick/codex": None}
        broken["ranked_by_cpu"] = ["cli/tick/codex"]
        return subprocess.CompletedProcess(args, 0, json.dumps(broken).encode())

    monkeypatch.setattr(native_reports.subprocess, "run", run)
    assert telemetry_store.command("report") == 0
    assert len(calls) == 1
    assert json.loads(capsys.readouterr().out) == report([b"partial", b"other\n"])

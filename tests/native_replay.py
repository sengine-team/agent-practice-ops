"""Compare built readers against the Python implementations in a scratch home."""

from __future__ import annotations

import json
import os
import shutil
import tempfile
from pathlib import Path

from agent_ops import cleanup_events, native_reports, ops_telemetry, telemetry_report


def sample(n: int) -> bytes:
    kind, op = (("cli", "tick"), ("hook", "Stop"), ("cli", "status"))[n % 3]
    row = {
        "v": 1,
        "kind": kind,
        "op": op,
        "source": "codex" if n % 5 else "agent-ops",
        "status": "ok" if n % 7 else "error",
        "division": "unknown",
        "invocation": f"{n:016x}",
        "boot_id": f"00000000-0000-0000-0000-{n % 2:012x}",
        "start_ns": n,
        "start_mono_ns": n * 10,
        "elapsed_ns": n % 501,
        "user_us": n % 100,
        "sys_us": n % 10,
        "peak_rss_kib": None if n % 3 else n,
        "exit_code": 0 if n % 7 else None,
    }
    return json.dumps(row, separators=(",", ":")).encode() + b"\n"


def replay(root: Path) -> None:
    events = root / "events.jsonl"
    events.write_bytes(b'{"ts":1.25}\n{"ts":2}\n{"ts":true}\n' * 10000)
    with events.open("rb") as stream:
        expected = cleanup_events._scan(stream, 2.0)
        stream.seek(0)
        assert native_reports.event_count(stream, 2.0) == expected == 10000
    assert cleanup_events.prune_events(events, 2.0, apply=True).removed == expected
    assert events.read_bytes() == b'{"ts":2}\n{"ts":true}\n' * 10000

    one, two = root / "one", root / "two"
    one.write_bytes(b"".join(sample(n) for n in range(2000)) + b"partial")
    boundary = sample(2000).rstrip().ljust(1023)
    two.write_bytes(
        b'\n{"v":2}\n' + boundary + b"\n" + boundary + b"\r\n" + sample(2000)
    )
    with one.open("rb") as a, two.open("rb") as b:
        result = native_reports.telemetry(
            (a.fileno(), b.fileno()), ops_telemetry.OPERATIONS, ops_telemetry.SOURCES
        )
        assert a.tell() == b.tell() == 0
        assert result == telemetry_report.report(
            line for file in (a, b) for line in file
        )

    # Python accepts these forms even when the native JSON parser cannot.
    for frame in (
        sample(0).replace(b'"start_ns":0', b'"start_ns":-0'),
        sample(0).replace(b'{"v"', b'{"extra":NaN,"v"'),
        b"\xef\xbb\xbf" + sample(0),
    ):
        two.write_bytes(frame)
        with one.open("rb") as a, two.open("rb") as b:
            result = native_reports.telemetry(
                (a.fileno(), b.fileno()),
                ops_telemetry.OPERATIONS,
                ops_telemetry.SOURCES,
            )
            assert result is None
            assert a.tell() == b.tell() == 0
            assert telemetry_report.report(b)["rejected"] == 0


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as temp:
        home = Path(temp)
        os.environ["HOME"] = temp
        folder = home / ".local/libexec/agent-ops"
        folder.mkdir(parents=True)

        for name in ("ops-event-count", "ops-telemetry"):
            shutil.copy(
                Path("native/ops-usage-filter/target/release") / name,
                folder / f"{name}-v1",
            )
        replay(home)

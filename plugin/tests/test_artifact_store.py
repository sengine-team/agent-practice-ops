"""Replay untrusted producer receipts through the read-only artifact command."""

from __future__ import annotations

import base64
import json
from hashlib import sha256
from pathlib import Path

import pytest
from agent_ops import cli
from agent_ops.jsontypes import loads_object

_OUTPUT = b"#!/bin/sh\nexit 42\n\x00"


def _receipt(unit: str, attempt: str, data: bytes) -> dict[str, object]:
    return {
        "unit": unit,
        "attempt": attempt,
        "name": "result",
        "inputs": [],
        "sha256": sha256(data).hexdigest(),
        "payload_b64": base64.b64encode(data).decode(),
    }


def _snapshot(case: str) -> bytes:
    slot = {"slot": "source", "unit": "a", "name": "result"}
    first = _receipt("a", "1", b"original")
    second = _receipt("a", "2", b"replacement")
    consumer = _receipt("b", "1", _OUTPUT)
    consumer["inputs"] = [{**slot, "attempt": "1", "sha256": first["sha256"]}]
    units = [
        {
            "unit": "a",
            "name": "result",
            "selected": "2" if case == "stale" else "1",
            "slots": [],
        },
        {"unit": "b", "name": "result", "selected": "1", "slots": [slot]},
    ]
    if case == "corrupt":
        first["payload_b64"] = "QQ=="
    if case == "undeclared":
        consumer["inputs"] = []
    receipts = [first, second, consumer]
    if case == "duplicate":
        receipts.append(first)
    return json.dumps({"run": "run", "units": units, "receipts": receipts}).encode()


@pytest.mark.parametrize(
    "case",
    [
        "dry",
        "copy",
        "wrong-run",
        "wrong-attempt",
        "wrong-sha",
        "wrong-snapshot",
        "corrupt",
        "undeclared",
        "duplicate",
        "stale",
        "symlink",
    ],
)
def test_retrieve(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], case: str
) -> None:
    source = tmp_path / "snapshot"
    raw = _snapshot(case)
    _ = source.write_bytes(raw)
    target = source
    if case == "symlink":
        target = tmp_path / "alias"
        target.symlink_to(source)
    args = [
        "artifact",
        "--snapshot",
        str(target),
        "--snapshot-sha256",
        "0" * 64 if case == "wrong-snapshot" else sha256(raw).hexdigest(),
        "--run",
        "other" if case == "wrong-run" else "run",
        "--unit",
        "b",
        "--name",
        "result",
        "--attempt",
        "2" if case == "wrong-attempt" else "1",
        "--sha256",
        "1" * 64 if case == "wrong-sha" else sha256(_OUTPUT).hexdigest(),
    ]
    if case != "dry":
        args.append("--materialize")
    code = cli.main(args)
    captured = capsys.readouterr()
    assert source.read_bytes() == raw
    if case not in ("dry", "copy"):
        assert code == 1
        assert not captured.out
        return
    assert code == 0
    receipt = loads_object(captured.out)
    assert receipt is not None
    assert receipt["scope"] == "scratch"
    output = receipt["path"]
    if case == "dry":
        assert output is None
        return
    assert isinstance(output, str)
    artifact = Path(output)
    try:
        assert artifact.read_bytes() == _OUTPUT
        assert artifact.stat().st_mode & 0o777 == 0o400
        assert artifact.parent.stat().st_mode & 0o777 == 0o700
    finally:
        artifact.unlink()
        artifact.parent.rmdir()

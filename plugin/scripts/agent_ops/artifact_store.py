"""Read a pinned scratch snapshot. Never use a worker receipt as a gate result."""

from __future__ import annotations

import base64
import json
import os
import re
import stat
import sys
import tempfile
from hashlib import sha256
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import artifact_lineage as lineage
from agent_ops.jsontypes import JsonObject, is_list

if TYPE_CHECKING:
    import argparse


def register(parser: argparse.ArgumentParser) -> None:
    """Document the portable, self-contained run snapshot at the point of use."""
    parser.description = (
        "Verify one scratch artifact without running it or satisfying any gate. "
        "Use the coordinating worker's snapshot SHA-256 and expected output SHA-256. "
        "Snapshot JSON has run, units and receipts. Each unit has unit, name, "
        "selected (attempt ID), slots (slot, unit, name objects). Each receipt "
        "has unit, name, attempt, sha256, payload_b64 and inputs (slot, unit, name, "
        "attempt, sha256 objects). References belong to the snapshot run."
    )
    _ = parser.add_argument("--snapshot", required=True, type=Path)
    for field in ("run", "unit", "name", "attempt", "snapshot-sha256", "sha256"):
        _ = parser.add_argument("--" + field, required=True)
    _ = parser.add_argument(
        "--materialize",
        action="store_true",
        help="copy verified bytes into a new private directory under /tmp (default only verifies)",
    )


def _object(pairs: list[tuple[str, object]]) -> JsonObject:
    result = JsonObject(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate JSON key")
    return result


def _fields(row: JsonObject, keys: str) -> None:
    if set(row) != set(keys.split()):
        raise ValueError(f"expected fields {keys}")


def _text(row: JsonObject, field: str) -> str:
    value = row.get(field)
    if not isinstance(value, str):
        raise ValueError(f"expected text for {field}")
    return value


def _rows(row: JsonObject, name: str, limit: int) -> list[JsonObject]:
    raw = row.get(name)
    if (
        not is_list(raw)
        or len(raw) > limit
        or not all(isinstance(x, JsonObject) for x in raw)
    ):
        raise ValueError(f"invalid or oversized {name}")
    return [x for x in raw if isinstance(x, JsonObject)]


def _key(run: str, row: JsonObject) -> lineage.Key:
    return lineage.Key(run, _text(row, "unit"), _text(row, "name"))


def _ref(run: str, row: JsonObject) -> lineage.Ref:
    return lineage.Ref(_key(run, row), _text(row, "attempt"))


def _input(run: str, row: JsonObject) -> lineage.Input:
    _fields(row, "slot unit name attempt sha256")
    return lineage.Input(_text(row, "slot"), _ref(run, row), _text(row, "sha256"))


def _slot(run: str, row: JsonObject) -> tuple[str, lineage.Key]:
    _fields(row, "slot unit name")
    return _text(row, "slot"), _key(run, row)


def snapshot(data: bytes, run: str) -> lineage.Snapshot:
    value: object = json.loads(data, object_pairs_hook=_object)
    if not isinstance(value, JsonObject) or value.get("run") != run:
        raise ValueError("wrong snapshot run")
    _fields(value, "run units receipts")
    units: list[lineage.Unit] = []
    selected: list[tuple[lineage.Key, lineage.Ref]] = []
    receipts: list[lineage.Receipt] = []
    payloads: list[tuple[lineage.Ref, bytes]] = []
    for row in _rows(value, "units", 8):
        _fields(row, "unit name selected slots")
        key = _key(run, row)
        slots = tuple(_slot(run, item) for item in _rows(row, "slots", 4))
        units.append(lineage.Unit(key, slots))
        selected.append((key, lineage.Ref(key, _text(row, "selected"))))
    for row in _rows(value, "receipts", 32):
        _fields(row, "unit name attempt sha256 inputs payload_b64")
        ref = _ref(run, row)
        inputs = tuple(_input(run, item) for item in _rows(row, "inputs", 4))
        receipts.append(lineage.Receipt(ref, _text(row, "sha256"), inputs))
        payloads.append(
            (ref, base64.b64decode(_text(row, "payload_b64"), validate=True))
        )
    return lineage.Snapshot(
        lineage.Declaration(run, tuple(units)),
        tuple(receipts),
        tuple(payloads),
        tuple(selected),
    )


def _read(path: Path, pin: str) -> bytes:
    limit = 4 * 1024**2
    with os.fdopen(
        os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb"
    ) as source:
        info = os.fstat(source.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
            raise ValueError("snapshot must be a regular file up to 4 MiB")
        data = source.read(limit + 1)
    if len(data) != info.st_size or sha256(data).hexdigest() != pin:
        raise ValueError("snapshot changed or digest differs")
    return data


def _copy(data: bytes) -> Path:
    folder = Path(tempfile.mkdtemp(prefix="ops-artifact-", dir="/tmp"))
    output = folder / "payload"
    try:
        with output.open("xb") as stream:
            _ = stream.write(data)
        output.chmod(0o400)
        if output.read_bytes() != data:
            raise ValueError("artifact readback differs")
    except (OSError, ValueError):
        output.unlink(missing_ok=True)
        folder.rmdir()
        raise
    return output


def command(args: argparse.Namespace) -> int:
    try:
        run, unit, name, attempt = map(
            str, (args.run, args.unit, args.name, args.attempt)
        )
        if not all(
            re.fullmatch("[!-~]{1,64}", key) for key in (run, unit, name, attempt)
        ):
            raise ValueError("invalid requested identity")
        raw = _read(Path(args.snapshot), str(args.snapshot_sha256))
        requested = lineage.Ref(lineage.Key(run, unit, name), attempt)
        data = lineage.read_verdict(snapshot(raw, run), requested)
        if data is None or sha256(data).hexdigest() != args.sha256:
            raise ValueError(
                "requested artifact is stale, unknown, unselected or differs from expected bytes"
            )
        output = _copy(data) if args.materialize else None
        print(
            json.dumps(
                {
                    "scope": "scratch",
                    "run": run,
                    "unit": unit,
                    "name": name,
                    "attempt": attempt,
                    "snapshot_sha256": args.snapshot_sha256,
                    "sha256": args.sha256,
                    "bytes": len(data),
                    "path": str(output) if output else None,
                },
                sort_keys=True,
            )
        )
    except (ValueError, OSError, RecursionError) as exc:
        print(f"agent-ops artifact: {exc}", file=sys.stderr)
        return 1
    return 0

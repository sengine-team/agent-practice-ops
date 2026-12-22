"""Brief audit restore."""

from __future__ import annotations

import hashlib
import json
import re
from typing import TYPE_CHECKING

from agent_ops import briefs, divisions_io
from agent_ops.jsontypes import JsonObject, is_list, loads_object

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path


def digest(value: object) -> str:
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


def source(root: Path, division: str) -> Path:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", division):
        raise ValueError("use an exact division name")
    path = root / "briefs" / f"{division}.json"
    if path.is_symlink() or path.parent.is_symlink():
        raise ValueError("redirected brief ledger")
    if path.exists() and not path.is_file():
        raise ValueError("brief ledger is not a regular file")
    return path


def read(path: Path) -> dict[str, JsonObject]:
    if path.is_symlink() or not path.is_file():
        raise ValueError("invalid brief ledger")
    values: object = json.loads(
        path.read_text(encoding="utf-8"), object_pairs_hook=JsonObject
    )
    if not is_list(values):
        raise ValueError("invalid brief ledger")
    rows: dict[str, JsonObject] = {}
    for row in values:
        if (
            not isinstance(row, JsonObject)
            or not (item := briefs.brief_from_json(row))
            or item.division != path.stem
            or not item.id
            or item.id in rows
        ):
            raise ValueError("invalid or duplicate brief")
        rows[item.id] = row
    return rows


def receipt_path(root: Path, division: str, token: str) -> Path:
    folder = root / "brief-audits" / division
    if folder.parent.is_symlink() or folder.is_symlink():
        raise ValueError("redirected audit receipt directory")
    return folder / f"{token}.json"


def _receipt_record(
    root: Path, division: str, token: str
) -> tuple[Path, JsonObject, JsonObject]:
    if not re.fullmatch("[a-f0-9]{32}", token):
        raise ValueError("invalid receipt")
    receipt = receipt_path(root, division, token)
    if receipt.is_symlink() or not receipt.is_file():
        raise ValueError("wrong receipt")
    record = loads_object(receipt.read_text(encoding="utf-8"))
    if not record or record.get("division") != division or record.get("token") != token:
        raise ValueError("wrong receipt")
    edits = record.get("edits")
    if not isinstance(edits, JsonObject) or not edits:
        raise ValueError("invalid receipt")
    if type(record.get("version")) is int and record.get("version") == 1:
        if record.get("edits_digest") != digest(edits):
            raise ValueError("invalid receipt")
    elif set(record) != {"edits", "division", "token"}:
        raise ValueError("invalid receipt")
    return receipt, record, edits


def _restore(current: Mapping[str, JsonObject], edits: Mapping[str, object]) -> None:
    for key, proof in edits.items():
        row = current.get(key)
        if (
            not isinstance(proof, JsonObject)
            or not isinstance(row, JsonObject)
            or row.pop("work", None) != "history"
            or digest(row) != proof.get("before")
        ):
            raise ValueError("changed brief, undo refused")


def undo(root: Path, division: str, token: str) -> int:
    path = source(root, division)
    receipt, _record, edits = _receipt_record(root, division, token)
    with divisions_io.file_lock(path):
        current = read(path)
        _restore(current, edits)
        divisions_io.write_json_list(path, list(current.values()))
        _ = receipt.rename(receipt.with_suffix(".undone"))
    return len(edits)

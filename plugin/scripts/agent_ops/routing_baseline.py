"""Freeze history and verify the same audit offline in later processes."""

from __future__ import annotations

import argparse
import json
import shutil
import sqlite3
import sys
import time
from contextlib import closing
from pathlib import Path
from uuid import uuid4

from agent_ops.routing_baseline_capture import (
    CAPTURE_FILES,
    WINDOW,
    JsonObject,
    copy_completions,
    copy_database,
    fingerprint,
    read_json,
    readonly,
    seal,
    write_json,
)
from agent_ops.routing_baseline_completions import completion_report
from agent_ops.routing_baseline_pricing import load_book
from agent_ops.routing_baseline_reconcile import raw_facts, reconciliation

MANIFEST = "manifest.json"
RECEIPT = "receipt.json"
READERS = (
    "routing_baseline.py",
    "routing_baseline_capture.py",
    "routing_baseline_completions.py",
    "routing_baseline_pricing.py",
    "routing_baseline_reconcile.py",
)


def reader_revision() -> str:
    from hashlib import sha256

    code = Path(__file__).resolve().parent
    digests = [str(fingerprint(code / name)["sha256"]) for name in READERS]
    return sha256("\n".join(digests).encode()).hexdigest()


def report(root: Path) -> dict[str, object]:
    raw, observations = completion_report(root / "completions.jsonl", WINDOW)
    with closing(readonly(root / "dashboard.sqlite3", frozen=True)) as db:
        return {
            "usage_facts": raw_facts(db, WINDOW),
            "completions": raw,
            "reconciliation": reconciliation(db, WINDOW, observations),
        }


def freeze(root: Path, state: Path, prices: Path, host: str) -> None:
    """Create a fresh private capture and receipt as a unit."""
    root.mkdir(mode=0o700)
    try:
        start = time.time_ns()
        db = copy_database(state / "dashboard.sqlite3", root / "dashboard.sqlite3")
        completions = copy_completions(
            state / "usage/completions.jsonl", root / "completions.jsonl"
        )
        _ = shutil.copyfile(prices, root / "rates.json")
        book = load_book(root / "rates.json")
        manifest = {
            "capture_id": uuid4().hex,
            "hosts": [host],
            "window": WINDOW,
            "started_ns": start,
            "completed_ns": time.time_ns(),
            "reader_revision": reader_revision(),
            "role_mapping": {
                "orchestration": "orchestration",
                "oversee_division": "oversee",
            },
            "rates": book.version,
            "files": {name: fingerprint(root / name) for name in CAPTURE_FILES},
            "sources": {"dashboard": db, "completions": completions},
        }
        write_json(root / MANIFEST, manifest)
        for name in (*CAPTURE_FILES, MANIFEST):
            seal(root / name)
        write_json(
            root / RECEIPT,
            {"manifest": fingerprint(root / MANIFEST), "report": report(root)},
        )
        seal(root / RECEIPT)
        root.chmod(0o500)
    except (OSError, ValueError, sqlite3.Error):
        shutil.rmtree(root)
        raise


def verify(root: Path, receipt_path: Path) -> dict[str, object]:
    """Authenticate frozen file bytes against a separately trusted receipt."""
    receipt = read_json(receipt_path)
    match receipt:
        case JsonObject() if "manifest" in receipt and "report" in receipt:
            seal_record = receipt["manifest"]
            expected = receipt["report"]
            if seal_record != fingerprint(root / MANIFEST):
                raise ValueError("Manifest differs from trusted receipt")
        case _:
            raise ValueError("Invalid trusted receipt")
    manifest = read_json(root / MANIFEST)
    match manifest:
        case JsonObject() as record:
            files = record.get("files")
            revision = record.get("reader_revision")
            window = record.get("window")
            if revision != reader_revision() or window != list(WINDOW):
                raise ValueError("Unsupported audit reader or window")
            if files != {name: fingerprint(root / name) for name in CAPTURE_FILES}:
                raise ValueError("Frozen input differs from manifest")
        case _:
            raise ValueError("Invalid manifest")
    result = report(root)
    if result != expected:
        raise ValueError("Reopened report differs from trusted receipt")
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    freeze_action = actions.add_parser("freeze")
    for name in ("capture", "state", "ratebook"):
        _ = freeze_action.add_argument(name, type=Path)
    _ = freeze_action.add_argument("--host", required=True)
    audit_action = actions.add_parser("audit")
    _ = audit_action.add_argument("capture", type=Path)
    _ = audit_action.add_argument("--receipt", type=Path, required=True)
    options = vars(parser.parse_args())
    try:
        match options:
            case {
                "action": "freeze",
                "capture": Path() as root,
                "state": Path() as state,
                "ratebook": Path() as prices,
                "host": str(host),
            }:
                freeze(root, state, prices, host)
            case {
                "action": "audit",
                "capture": Path() as root,
                "receipt": Path() as receipt,
            }:
                print(json.dumps(verify(root, receipt), sort_keys=True))
            case _:
                raise ValueError("Missing audit arguments")
    except (ValueError, OSError, sqlite3.Error) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

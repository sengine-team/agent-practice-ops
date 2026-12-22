"""Offline feature claims and idempotent observations. No dispatcher access."""

from __future__ import annotations

import json
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops.jsontypes import JsonObject
from agent_ops.routing_baseline_pricing import load_book

if TYPE_CHECKING:
    import argparse
    from collections.abc import Sequence

from agent_ops.routing_trial_draw import draw as _draw
from agent_ops.routing_trial_draw import text as _text


def _decode(raw: str) -> JsonObject:
    row: object = json.loads(raw, object_pairs_hook=JsonObject)
    if not isinstance(row, JsonObject):
        raise ValueError("Need JSON object")
    return row


def _claim(
    db: sqlite3.Connection, row: JsonObject, seed: bytes | None, receipt: JsonObject
) -> None:
    group = _text(row, "group")
    policy = _text(row, "policy")
    if not seed:
        raise ValueError("Supply --seed for a new claim")
    receipt.update(_draw(row, seed))
    for raw, prior in db.execute(
        "SELECT payload,receipt FROM events WHERE event='claim'"
    ):
        other = _decode(str(raw))
        if other["group"] == group and (
            other["policy"] != policy
            or other["comparison"] != row["comparison"]
            or _decode(str(prior))["seed_digest"] != receipt["seed_digest"]
        ):
            raise ValueError("Group policy, comparison or seed changed")


def record(db: sqlite3.Connection, row: JsonObject, seed: bytes | None) -> JsonObject:
    feature = _text(row, "feature")
    kind = _text(row, "kind")
    event = "claim" if kind == "claim" else _text(row, "event")
    if kind not in {"claim", "attempt", "outcome", "followup"} or (
        kind != "claim" and event == "claim"
    ):
        raise ValueError("Invalid event")
    encoded = json.dumps(row, sort_keys=True, allow_nan=False)
    with db:
        _ = db.execute("BEGIN IMMEDIATE")
        _ = db.execute(
            "CREATE TABLE IF NOT EXISTS events(feature TEXT,event TEXT,payload TEXT,receipt TEXT,PRIMARY KEY(feature,event))"
        )
        _ = db.execute("CREATE TABLE IF NOT EXISTS suspended(feature TEXT PRIMARY KEY)")
        old: tuple[str, str] | None = db.execute(
            "SELECT payload,receipt FROM events WHERE feature=? AND event=?",
            (feature, event),
        ).fetchone()
        if old and old[0] != encoded:
            _ = db.execute("INSERT OR IGNORE INTO suspended VALUES (?)", (feature,))
        if db.execute("SELECT 1 FROM suspended WHERE feature=?", (feature,)).fetchone():
            return JsonObject(feature=feature, suspended=True)
        if old:
            return _decode(old[1])
        receipt = JsonObject(feature=feature, event=event)
        if kind == "claim":
            _claim(db, row, seed, receipt)
        elif not db.execute(
            "SELECT 1 FROM events WHERE feature=? AND event='claim'", (feature,)
        ).fetchone():
            raise ValueError("Claim feature first")
        elif (
            kind == "outcome"
            and db.execute(
                "SELECT 1 FROM events WHERE feature=? AND json_extract(payload,'$.kind')='outcome'",
                (feature,),
            ).fetchone()
        ):
            raise ValueError("Outcome already recorded")
        _ = db.execute(
            "INSERT INTO events VALUES (?,?,?,?)",
            (feature, event, encoded, json.dumps(receipt)),
        )
        return receipt


def register(parser: argparse.ArgumentParser) -> None:
    _ = parser.add_argument("trial_action", choices=("record", "report"))
    _ = parser.add_argument("--db", required=True, type=Path)
    _ = parser.add_argument(
        "--input", type=Path, help="One claim, attempt, outcome or followup JSON object"
    )
    _ = parser.add_argument("--seed", type=Path)
    _ = parser.add_argument("--rates", type=Path)


def command(args: argparse.Namespace) -> int:
    try:
        path = Path(args.db).resolve()
        read = args.trial_action == "report"
        with closing(
            sqlite3.connect(
                path.as_uri() + ("?mode=ro" if read else "?mode=rwc"), uri=True
            )
        ) as db:
            if read:
                from agent_ops.routing_trial_report import summarize

                events: Sequence[tuple[str, str, int]] = db.execute(
                    "SELECT payload,receipt,s.feature IS NOT NULL FROM events e LEFT JOIN suspended s USING(feature) ORDER BY e.rowid"
                ).fetchall()
                result = summarize(
                    [
                        (_decode(raw), _decode(receipt), bool(held))
                        for raw, receipt, held in events
                    ],
                    load_book(Path(args.rates)) if args.rates else None,
                )
            else:
                if not args.input:
                    raise ValueError("Supply --input")
                result = record(
                    db,
                    _decode(Path(args.input).read_text()),
                    Path(args.seed).read_bytes() if args.seed else None,
                )
        print(json.dumps(result, sort_keys=True))
    except (KeyError, ValueError, OSError, sqlite3.Error) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 1 if result.get("suspended") else 0

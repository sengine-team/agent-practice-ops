"""Operator-facing preview and apply for offline transcript archives."""

from __future__ import annotations

import json
import math
import sys
import tomllib
from pathlib import Path
from typing import TYPE_CHECKING, Protocol, TypeIs

from agent_ops.transcript_archive import (
    ColdTranscript,
    archive,
    grok_activity_path,
    preview,
)

if TYPE_CHECKING:
    import argparse


class ArchiveArgs(Protocol):
    archive_source: Path
    archive_cold_days: float
    archive_apply: bool


def register(parser: argparse.ArgumentParser) -> None:
    parser.description = (
        "Archive retired sessions with recorded Agent Ops completions. Configure "
        "[transcript_archive] offline_roots in Agent Ops config.toml with absolute, "
        "owner-controlled directories reserved for offline transcripts."
    )
    _ = parser.add_argument("archive_source", metavar="SOURCE", type=Path)
    _ = parser.add_argument(
        "--cold-days",
        dest="archive_cold_days",
        type=float,
        default=7.0,
        help="minimum number of days since recorded completion (default: 7)",
    )
    _ = parser.add_argument(
        "--apply",
        dest="archive_apply",
        action="store_true",
        help="archive the source after verification (default: read-only preview)",
    )


def _object(raw: object) -> TypeIs[dict[str, object]]:
    return isinstance(raw, dict)


def _list(raw: object) -> TypeIs[list[object]]:
    return isinstance(raw, list)


def _offline_root(path: Path, config: Path) -> Path:
    with config.open("rb") as handle:
        settings: object = tomllib.load(handle).get("transcript_archive")
    roots = settings.get("offline_roots") if _object(settings) else None
    if not _list(roots):
        raise ValueError(
            "Configure transcript_archive.offline_roots in Agent Ops config.toml"
        )
    allowed = [Path(raw) for raw in roots if isinstance(raw, str)]
    matches = [
        root for root in allowed if root.is_absolute() and path.is_relative_to(root)
    ]
    if not matches:
        raise ValueError("Source is outside the configured offline transcript roots")
    return max(matches, key=lambda root: len(root.parts))


def _matches_source(record: dict[str, object], path: Path) -> bool:
    raw_path = record.get("transcript_path")
    if not isinstance(raw_path, str):
        return False
    recorded = Path(raw_path)
    return recorded == path or (
        record.get("host") == "grok"
        and recorded.name == "usage.json"
        and grok_activity_path(recorded) == path
    )


def _completion_time(path: Path, ledger: Path) -> float:
    latest = 0.0
    with ledger.open(encoding="utf-8") as handle:
        for line in handle:
            try:
                record: object = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not _object(record):
                continue
            stamp = record.get("updated_at")
            completed = record.get("completed") is True and record.get(
                "completed_kind"
            ) in ("dispatch", "unit")
            if (
                (
                    isinstance(stamp, (float, int))
                    and not isinstance(stamp, bool)
                    and math.isfinite(stamp)
                    and stamp > latest
                )
                and completed
                and _matches_source(record, path)
            ):
                latest = stamp
    if not latest:
        raise ValueError("Source has no recorded Agent Ops completion")
    return latest


def cmd_args(args: ArchiveArgs, now: float, *, config: Path, state: Path) -> int:
    if not math.isfinite(args.archive_cold_days) or args.archive_cold_days <= 0:
        print("--cold-days must be positive and finite", file=sys.stderr)
        return 1
    source = args.archive_source.absolute()
    try:
        candidate = ColdTranscript(
            path=source,
            root=_offline_root(source, config),
            ended_at=_completion_time(source, state / "usage" / "completions.jsonl"),
            cutoff=now - args.archive_cold_days * 86400,
        )
        if args.archive_apply:
            archive(candidate)
            print(f"Archived {source}")
        else:
            preview(candidate)
            print(f"Cold candidate {source}. Apply requires writer exclusion.")
    except (OSError, ValueError) as exc:
        print(f"{source}: {exc}", file=sys.stderr)
        return 1
    return 0

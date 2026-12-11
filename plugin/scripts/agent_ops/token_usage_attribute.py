"""Completion attribution for finished dispatches and parallel run units."""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import divisions, divisions_match, paths, runs
from agent_ops.token_usage_codec import (
    decode_binding,
    decode_session,
    read_json_obj,
    str_field,
)
from agent_ops.token_usage_parsers import parse_transcript
from agent_ops.token_usage_store import (
    record_from_parsed,
    save_session_record,
)
from agent_ops.token_usage_types import (
    SessionRecord,
    TranscriptBinding,
    safe_name,
    usage_root,
)

if TYPE_CHECKING:
    from collections.abc import Sequence


@dataclass(frozen=True)
class UnitAttribution:
    """Target metadata for attributing token usage on unit completion."""

    run_id: str
    unit_id: str
    repo: Path | None = None
    sessions: tuple[str, ...] = ()
    now: float | None = None


@dataclass(frozen=True)
class _TargetMeta:
    run_id: str
    unit_id: str
    division: str
    repo: str
    kind: str


def _binding_candidates(
    folder: Path, run_id: str, unit_id: str, sessions: Sequence[str]
) -> list[Path]:
    names: list[str] = []
    if run_id and unit_id:
        names.append(f"unit-{safe_name(run_id)}-{safe_name(unit_id)}")
    if run_id:
        names.append(f"run-{safe_name(run_id)}")
    names.extend(f"session-{safe_name(sid)}" for sid in sorted(set(sessions) - {""}))
    return [folder / f"{name}.json" for name in names]


def _find_binding(
    run_id: str, unit_id: str, sessions: Sequence[str], state_dir: Path | None
) -> TranscriptBinding | None:
    folder = usage_root(state_dir) / "bindings"
    for path in _binding_candidates(folder, run_id, unit_id, sessions):
        raw = read_json_obj(path)
        binding = decode_binding(raw) if raw is not None else None
        if binding is not None:
            return binding
    return None


def _matches_target(
    rec: SessionRecord, run_id: str, unit_id: str, sid_set: set[str]
) -> bool:
    if rec.session_id in sid_set:
        return True
    return (
        bool(run_id)
        and rec.run_id == run_id
        and (not unit_id or rec.unit_id == unit_id)
    )


def _find_session(
    run_id: str, unit_id: str, sessions: Sequence[str], state_dir: Path | None
) -> SessionRecord | None:
    folder = usage_root(state_dir) / "sessions"
    if not folder.is_dir():
        return None
    sid_set = set(sessions) - {""}
    best: SessionRecord | None = None
    for path in sorted(folder.glob("*.json")):
        raw = read_json_obj(path)
        rec = decode_session(raw) if raw is not None else None
        if rec is None or not _matches_target(rec, run_id, unit_id, sid_set):
            continue
        if best is None or rec.updated_at > best.updated_at:
            best = rec
    return best


def _append_completion(record: SessionRecord, state_dir: Path | None) -> None:
    dest = usage_root(state_dir) / "completions.jsonl"
    dest.parent.mkdir(parents=True, exist_ok=True)
    with dest.open("a", encoding="utf-8") as fh:
        _ = fh.write(json.dumps(record.to_dict(include_turns=False)) + "\n")
    runs.log_event(
        "token-usage",
        completion_kind=record.completed_kind,
        run=record.run_id,
        unit=record.unit_id,
        division=record.division,
        repo=record.repo,
        host=record.host,
        model=record.model,
        turns=record.turn_count,
        total_input=record.cumulative.total_input,
        cache_read=record.cumulative.cache_read,
        cache_hit_rate=round(record.cumulative.cache_hit_rate, 4),
    )


def _binding_from_session(rec: SessionRecord, now: float) -> TranscriptBinding:
    return TranscriptBinding(
        host=rec.host,
        transcript_path=rec.transcript_path,
        division=rec.division,
        repo=rec.repo,
        run_id=rec.run_id,
        unit_id=rec.unit_id,
        mode=rec.mode,
        session_id=rec.session_id,
        updated_at=now,
    )


def _resolve_attributed_record(
    binding: TranscriptBinding | None, existing: SessionRecord | None, now: float
) -> SessionRecord | None:
    active_binding = binding or (
        _binding_from_session(existing, now) if existing is not None else None
    )
    if active_binding is None:
        return None
    parsed = parse_transcript(
        Path(active_binding.transcript_path), host=active_binding.host
    )
    if parsed.turn_count > 0:
        return record_from_parsed(active_binding, parsed, now=now, existing=existing)
    return existing


def _attribute_target(
    meta: _TargetMeta,
    sessions: Sequence[str],
    state_dir: Path | None,
    now: float,
) -> SessionRecord | None:
    raw_binding = _find_binding(meta.run_id, meta.unit_id, sessions, state_dir)
    raw_session = _find_session(meta.run_id, meta.unit_id, sessions, state_dir)
    binding = (
        raw_binding.with_scope(meta.division, meta.repo, meta.run_id, meta.unit_id)
        if raw_binding is not None
        else None
    )
    existing = (
        raw_session.with_scope(meta.division, meta.repo, meta.run_id, meta.unit_id)
        if raw_session is not None
        else None
    )
    rec = _resolve_attributed_record(binding, existing, now)
    if rec is None:
        return None
    final = replace(rec, completed=True, completed_kind=meta.kind, updated_at=now)
    _ = save_session_record(final, state_dir)
    _append_completion(final, state_dir)
    return final


def attribute_dispatch(
    dispatch_id: str,
    *,
    division: str = "",
    repo: str = "",
    state_dir: Path | None = None,
    now: float | None = None,
) -> SessionRecord | None:
    """Attribute final token & cache totals when a dispatch completes."""
    moment = time.time() if now is None else now
    root = paths.state_dir() if state_dir is None else state_dir
    meta_obj = read_json_obj(root / "dispatches" / f"{dispatch_id}.json")
    div = division or (str_field(meta_obj, "division") if meta_obj else "")
    repo_raw = repo or (str_field(meta_obj, "repo") if meta_obj else "")
    target = _TargetMeta(
        run_id=dispatch_id,
        unit_id="",
        division=div,
        repo=Path(repo_raw).name if repo_raw else "",
        kind="dispatch",
    )
    return _attribute_target(target, (), state_dir, moment)


def attribute_unit(
    req: UnitAttribution, *, state_dir: Path | None = None
) -> SessionRecord | None:
    """Attribute final token & cache totals when a parallel run unit completes."""
    moment = time.time() if req.now is None else req.now
    repo_name = req.repo.name if req.repo is not None else ""
    div = ""
    if req.repo is not None and req.repo.is_dir():
        loaded = divisions.load_divisions()
        if loaded:
            div = divisions_match.resolve_division(req.repo, loaded).name
    target = _TargetMeta(
        run_id=req.run_id,
        unit_id=req.unit_id,
        division=div,
        repo=repo_name,
        kind="unit",
    )
    return _attribute_target(target, req.sessions, state_dir, moment)

"""Deterministic hook transcript capture and session usage persistence."""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import (
    divisions,
    runs,
)

if TYPE_CHECKING:
    from collections.abc import Mapping

    from agent_ops.token_usage_types import (
        ParsedTranscript,
        SessionRecord,
        TranscriptBinding,
    )


@dataclass(frozen=True)
class HookCapture:
    """Inputs captured from one host hook call for transcript tracking."""

    host: str
    event_name: str
    environ: Mapping[str, str]
    payload: Mapping[str, object]
    cwd: str = ""
    session_id: str = ""
    now: float | None = None


def _transcript_from_payload(host: str, payload: Mapping[str, object]) -> str:
    tp = str(
        payload.get("transcript_path") or payload.get("transcriptPath") or ""
    ).strip()
    if tp or host != "agy":
        return tp
    cid = str(payload.get("conversationId") or payload.get("session_id") or "").strip()
    if not cid:
        return ""
    return str(
        Path.home()
        / ".gemini/antigravity-cli/brain"
        / cid
        / ".system_generated/logs/transcript.jsonl"
    )


def _repo_name_from_cwd(cwd: str) -> str:
    if not cwd:
        return ""
    cur = Path(cwd)
    return next(
        (p.name for p in (cur, *cur.parents) if (p / ".git").exists()), cur.name
    )


def _resolve_division_name(environ: Mapping[str, str], cwd: str, mode: str) -> str:
    explicit = (
        environ.get("AGENT_OPS_DIVISION", "").strip()
        or environ.get("AGENT_RUNS_DIVISION", "").strip()
    )
    if explicit:
        return explicit
    if mode in ("route", "oversee"):
        return "oversee"
    loaded = divisions.load_divisions() if cwd and Path(cwd).is_dir() else {}
    from agent_ops import divisions_match

    return divisions_match.resolve_division(Path(cwd), loaded).name if loaded else ""


def _binding_from_capture(capture: HookCapture, now: float) -> TranscriptBinding | None:
    tp = _transcript_from_payload(capture.host, capture.payload)
    if not tp:
        return None
    env = capture.environ
    mode = (
        env.get("AGENT_OPS_MODE", "").strip() or env.get("AGENT_RUNS_MODE", "").strip()
    )
    run_id = (
        env.get("AGENT_OPS_DISPATCH_ID", "").strip()
        or env.get("AGENT_RUNS_RUN_ID", "").strip()
    )
    from agent_ops.token_usage_types import TranscriptBinding

    return TranscriptBinding(
        host=capture.host,
        transcript_path=tp,
        division=_resolve_division_name(env, capture.cwd, mode),
        repo=env.get("AGENT_OPS_REPO", "").strip() or _repo_name_from_cwd(capture.cwd),
        run_id=run_id,
        unit_id=env.get("AGENT_RUNS_UNIT", "").strip(),
        mode=mode,
        session_id=capture.session_id,
        updated_at=now,
    )


def _binding_keys(binding: TranscriptBinding) -> list[str]:
    from agent_ops.token_usage_types import safe_name, session_key_for

    keys = [f"session-{safe_name(binding.session_id)}"] if binding.session_id else []
    if binding.run_id:
        tag = (
            f"unit-{safe_name(binding.run_id)}-{safe_name(binding.unit_id)}"
            if binding.unit_id
            else f"run-{safe_name(binding.run_id)}"
        )
        keys.append(tag)
    return keys or [f"t-{session_key_for(binding.host, binding.transcript_path)}"]


def _write_binding(binding: TranscriptBinding, state_dir: Path | None) -> None:
    from agent_ops.token_usage_types import usage_root

    folder = usage_root(state_dir) / "bindings"
    body = json.dumps(binding.to_dict(), indent=1) + "\n"
    for key in _binding_keys(binding):
        runs.atomic_write(folder / f"{key}.json", body)


def _pick(primary: str, existing: SessionRecord | None, attr: str) -> str:
    return primary or (str(getattr(existing, attr, "")) if existing is not None else "")


def record_from_parsed(
    binding: TranscriptBinding,
    parsed: ParsedTranscript,
    *,
    now: float,
    existing: SessionRecord | None = None,
) -> SessionRecord:
    """Build an updated ``SessionRecord`` merging binding metadata and parsed totals."""
    host = parsed.host if parsed.host and parsed.host != "unknown" else binding.host
    resolved_host = host or "unknown"
    from agent_ops.token_usage_types import SessionRecord, session_key_for

    return SessionRecord(
        session_key=session_key_for(resolved_host, parsed.transcript_path),
        host=resolved_host,
        model=_pick(parsed.model, existing, "model"),
        transcript_path=parsed.transcript_path,
        division=_pick(binding.division, existing, "division"),
        repo=_pick(binding.repo, existing, "repo"),
        run_id=_pick(binding.run_id, existing, "run_id"),
        unit_id=_pick(binding.unit_id, existing, "unit_id"),
        mode=_pick(binding.mode, existing, "mode"),
        session_id=_pick(binding.session_id, existing, "session_id"),
        updated_at=max(now, parsed.ended_at or 0.0),
        turn_count=parsed.turn_count,
        model_calls=parsed.model_calls,
        cumulative=parsed.cumulative,
        turns=parsed.turns,
        completed=existing.completed if existing else False,
        completed_kind=existing.completed_kind if existing else "",
    )


def save_session_record(record: SessionRecord, state_dir: Path | None = None) -> Path:
    """Persist one ``SessionRecord`` atomically under ``usage/sessions/``."""
    from agent_ops.token_usage_types import usage_root

    dest = usage_root(state_dir) / "sessions" / f"{record.session_key}.json"
    runs.atomic_write(dest, json.dumps(record.to_dict(), indent=1) + "\n")
    return dest


def record_hook_transcript(
    capture: HookCapture, *, state_dir: Path | None = None
) -> SessionRecord | None:
    """Bind transcript metadata on ``SessionStart`` and snapshot usage on ``Stop``."""
    if capture.event_name not in ("SessionStart", "Stop"):
        return None
    moment = time.time() if capture.now is None else capture.now
    binding = _binding_from_capture(capture, moment)
    if binding is None:
        return None
    _write_binding(binding, state_dir)
    if capture.event_name != "Stop":
        return None
    from agent_ops.token_usage_parsers import parse_transcript

    parsed = parse_transcript(Path(binding.transcript_path), host=binding.host)
    if parsed.turn_count == 0:
        return None
    from agent_ops.token_usage_types import session_key_for, usage_root

    key = session_key_for(parsed.host or binding.host, parsed.transcript_path)
    from agent_ops.token_usage_codec import decode_session, read_json_obj

    prev_raw = read_json_obj(usage_root(state_dir) / "sessions" / f"{key}.json")
    prev = decode_session(prev_raw) if prev_raw is not None else None
    record = record_from_parsed(binding, parsed, now=moment, existing=prev)
    _ = save_session_record(record, state_dir)
    return record

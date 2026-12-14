"""Host detection and transcript parsing entry points for ``agent_ops.token_usage``."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops.jsontypes import JsonObject, loads_object
from agent_ops.token_usage_claude_agy import parse_agy_objects, parse_claude_objects
from agent_ops.token_usage_codec import is_grok_usage_doc, resolve_grok_transcript
from agent_ops.token_usage_codex_grok import (
    parse_codex_objects,
    parse_grok_objects,
)
from agent_ops.token_usage_types import (
    ParsedTranscript,
    TokenBuckets,
    TurnUsage,
    combine_buckets,
)

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence


def _dominant_model(turns: Sequence[TurnUsage], fallback: str = "") -> str:
    counts: dict[str, int] = {}
    for turn in turns:
        if turn.model:
            counts[turn.model] = counts.get(turn.model, 0) + 1
    return max(counts.items(), key=lambda pair: pair[1])[0] if counts else fallback


def _reindex(turns: Sequence[TurnUsage]) -> tuple[TurnUsage, ...]:
    return tuple(
        TurnUsage(idx + 1, t.buckets, t.model, t.timestamp, t.model_calls)
        for idx, t in enumerate(turns)
    )


def _host_from_path(path: Path | None) -> str:
    if path is None:
        return ""
    raw = str(path).lower()
    checks = (
        ("claude", "/.claude/" in raw),
        ("codex", "/.codex/" in raw or path.name.startswith("rollout-")),
        ("grok", "/.grok/" in raw or path.name == "updates.jsonl"),
        ("agy", "antigravity-cli" in raw or path.name == "transcript.jsonl"),
    )
    return next((name for name, matched in checks if matched), "")


def _host_for_object(obj: JsonObject) -> str:
    kind = obj.get("type")
    rules = (
        ("codex", kind in ("token_usage_record", "session_meta", "turn_context")),
        ("codex", kind == "event_msg" and isinstance(obj.get("payload"), JsonObject)),
        ("grok", is_grok_usage_doc(obj)),
        ("grok", isinstance(obj.get("params"), JsonObject) and bool(obj.get("method"))),
        ("claude", kind == "assistant" and isinstance(obj.get("message"), JsonObject)),
        (
            "agy",
            "step_index" in obj
            and ("input_tokens" in obj or "cache_read_tokens" in obj),
        ),
    )
    return next((name for name, matched in rules if matched), "")


def detect_host(path: Path | None, objects: Sequence[JsonObject]) -> str:
    """Identify which host produced a transcript from its content or file path."""
    for obj in objects:
        if detected := _host_for_object(obj):
            return detected
    return _host_from_path(path) or "unknown"


def _decode_objects(lines: Iterable[str]) -> list[JsonObject]:
    raw = list(lines)
    first = next((line for line in raw if line.strip()), "")
    if (
        first
        and loads_object(first) is None
        and (whole := loads_object("\n".join(raw))) is not None
    ):
        return [whole]
    return [obj for line in raw if (obj := loads_object(line)) is not None]


def parse_lines(
    lines: Iterable[str], *, host: str = "", transcript_path: str = ""
) -> ParsedTranscript:
    """Parse per-turn and cumulative token usage from transcript JSONL or JSON lines."""
    objects = _decode_objects(lines)
    path_obj = Path(transcript_path) if transcript_path else None
    resolved_host = host.strip().lower() or detect_host(path_obj, objects)
    parsers = {
        "claude": parse_claude_objects,
        "codex": parse_codex_objects,
        "grok": parse_grok_objects,
        "agy": parse_agy_objects,
    }
    parser = parsers.get(resolved_host)
    raw_turns, fallback_model = parser(objects) if parser is not None else ([], "")
    turns = _reindex(raw_turns)
    stamps = [t.timestamp for t in turns if t.timestamp is not None]
    return ParsedTranscript(
        host=resolved_host,
        transcript_path=transcript_path,
        model=_dominant_model(turns, fallback_model),
        turns=turns,
        cumulative=combine_buckets(turn.buckets for turn in turns),
        started_at=min(stamps) if stamps else None,
        ended_at=max(stamps) if stamps else None,
    )


def resolve_transcript_file(path: Path, host: str = "") -> Path:
    """Resolve host transcript aliases to the file containing token usage."""
    if host == "grok" or "/.grok/" in str(path):
        return resolve_grok_transcript(path)
    return path


def parse_transcript(path: Path, *, host: str = "") -> ParsedTranscript:
    """Read and parse token usage from a host transcript file on disk."""
    target = resolve_transcript_file(path, host)
    path_host = _host_from_path(target)
    resolved_host = "grok" if path_host == "grok" else host.strip().lower()
    fallback_host = resolved_host or path_host or "unknown"
    try:
        text = target.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ParsedTranscript(fallback_host, str(target), "", (), TokenBuckets())
    return parse_lines(
        text.splitlines(), host=resolved_host, transcript_path=str(target)
    )

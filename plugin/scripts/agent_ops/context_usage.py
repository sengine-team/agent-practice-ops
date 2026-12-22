"""Real per-session context token tracking across agy, grok, claude, and codex."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping

_TOKEN_RE = re.compile(
    r'"(input_tokens|cache_read_tokens|cache_read_input_tokens|'
    r'cache_creation_input_tokens|inputTokens|totalTokens)"\s*:\s*(\d+)'
)


def _state_root(
    state_dir: Path | None = None, environ: Mapping[str, str] | None = None
) -> Path:
    if state_dir is not None:
        return state_dir
    env_map = os.environ if environ is None else environ
    if raw := env_map.get("AGENT_OPS_STATE_DIR", "").strip():
        return Path(raw).expanduser()
    xdg = env_map.get("XDG_STATE_HOME", "").strip()
    base = Path(xdg).expanduser() if xdg else Path.home() / ".local/state"
    return base / "agent-ops"


def note_route_transcript(
    host: str,
    event_name: str,
    environ: Mapping[str, str],
    payload: Mapping[str, object],
) -> None:
    """Record the active transcript file path for a standing overseer session."""
    if environ.get("AGENT_RUNS_MODE") != "route" or event_name not in {
        "SessionStart",
        "Stop",
    }:
        return
    tp = str(
        payload.get("transcript_path") or payload.get("transcriptPath") or ""
    ).strip()
    if not tp and host == "agy":
        cid = str(
            payload.get("conversationId") or payload.get("session_id") or ""
        ).strip()
        if cid:
            tp = str(
                Path.home()
                / ".gemini/antigravity-cli/brain"
                / cid
                / ".system_generated/logs/transcript.jsonl"
            )
    if not tp:
        return
    key = (
        environ.get("AGENT_OPS_DIVISION")
        or environ.get("AGENT_RUNS_DIVISION")
        or "oversee"
    ).strip()
    dest = _state_root(environ=environ) / "transcripts" / f"{key}.path"
    dest.parent.mkdir(parents=True, exist_ok=True)
    _ = dest.write_text(tp + "\n", encoding="utf-8")


def parse_latest_context_tokens(text: str) -> int:
    """Extract the latest turn's input/context token count from JSONL tail text."""
    for line in reversed(text.splitlines()):
        matches = _TOKEN_RE.findall(line)
        if not matches:
            continue
        vals = {k: int(v) for k, v in matches}
        if "totalTokens" in vals:
            return vals["totalTokens"]
        if "inputTokens" in vals:
            return vals["inputTokens"]
        total = (
            vals.get("input_tokens", 0)
            + vals.get("cache_read_tokens", 0)
            + vals.get("cache_read_input_tokens", 0)
            + vals.get("cache_creation_input_tokens", 0)
        )
        if total > 0:
            return total
    return 0


def read_context_tokens(key: str, *, state_dir: Path | None = None) -> int:
    """Read real context token usage from the recorded transcript for ``key``."""
    ptr = _state_root(state_dir) / "transcripts" / f"{key}.path"
    if not ptr.is_file():
        return 0
    from agent_ops.transcript_archive import read_archive_edges, resolve_source

    try:
        tpath = Path(ptr.read_text(encoding="utf-8").strip())
        source = resolve_source(tpath)
        if source.name.endswith(".jsonl.zst"):
            _, raw_tail, size = read_archive_edges(source, head_size=0, tail_size=65536)
        else:
            if not source.is_file():
                return 0
            size = source.stat().st_size
            with source.open("rb") as fh:
                if size > 65536:
                    _ = fh.seek(size - 65536)
                raw_tail = fh.read()
        tail = raw_tail.decode("utf-8", errors="ignore")
    except OSError:
        return 0
    tokens = parse_latest_context_tokens(tail)
    return tokens if tokens > 0 else size // 4

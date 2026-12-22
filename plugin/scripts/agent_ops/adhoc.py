"""Passive PreToolUse per-repo ad-hoc log recorder and garden summarizer."""

from __future__ import annotations

import collections
import hashlib
import json
import re
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import paths
from agent_ops.adhoc_classify import (
    AdhocMatch,
    classify,
    redact,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

__all__ = [
    "AdhocMatch",
    "adhoc_dir",
    "classify",
    "extract_blocked_detail",
    "record_pre_tool",
    "redact",
    "repo_log_path",
    "scan_adhoc",
]


_QUESTION_FOOTER = "Enter to select · ↑/↓ to navigate"


def _question_detail(lines: Sequence[str]) -> str:
    header = next((ln for ln in reversed(lines) if ln.startswith("☐ ")), "")
    topic = redact(header.removeprefix("☐ ").strip())[:120]
    return f"owner question: {topic}" if topic else "owner question"


def extract_blocked_detail(pane_text: str) -> str:
    """Extract a one-line permission-prompt summary from ``herdr agent read``."""
    from agent_ops.adhoc_prompt import approval_prompt_detail  # hook start-up

    lines = [line.strip() for line in pane_text.splitlines() if line.strip()]
    for idx, line in enumerate(lines):
        if line.startswith("Requesting permission for:"):
            rest = line.removeprefix("Requesting permission for:").strip()
            if not rest and idx + 1 < len(lines):
                rest = lines[idx + 1]
            return f"permission prompt: {redact(rest)[:120]}" if rest else ""
    if any(_QUESTION_FOOTER in line for line in lines):
        return _question_detail(lines)
    if "↑/↓ Navigate · enter Select · esc Skip" in lines:
        return "owner question"
    reason = next((line for line in lines if line.startswith("Reason:")), "")
    return redact(reason)[:140] if reason else approval_prompt_detail(lines, redact)


def _find_git_root(cwd: str) -> Path | None:
    if not cwd:
        return None
    try:
        cur = Path(cwd).resolve()
    except OSError:
        return None
    return next((p for p in (cur, *cur.parents) if (p / ".git").exists()), None)


def adhoc_dir() -> Path:
    """Directory holding per-repository ad-hoc shell command logs."""
    return paths.state_dir() / "adhoc"


def repo_log_path(repo: Path | None) -> Path:
    """JSONL log file for ``repo`` (or ``_global.jsonl`` outside a git repo)."""
    if repo is None:
        return adhoc_dir() / "_global.jsonl"
    resolved = str(repo.resolve())
    digest = hashlib.sha1(resolved.encode("utf-8")).hexdigest()[:8]
    safe = re.sub(r"[^A-Za-z0-9._-]", "_", repo.name) or "repo"
    return adhoc_dir() / f"{safe}-{digest}.jsonl"


def record_pre_tool(
    cwd: str, command: str, *, host: str, session_id: str, now: float
) -> bool:
    """Passively append one ad-hoc PreToolUse shell call to its repo log."""
    match = classify(command)
    if match is None:
        return False
    repo = _find_git_root(cwd)
    entry = {
        "ts": now,
        "repo": str(repo) if repo is not None else "",
        "host": host,
        "session": session_id,
        "category": match.category,
        "signature": match.signature,
        "sample": match.sample,
    }
    try:
        target = repo_log_path(repo)
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("a", encoding="utf-8") as handle:
            _ = handle.write(json.dumps(entry, sort_keys=True) + "\n")
    except OSError:
        return False
    return True


def _log_files(repos: Sequence[Path] | None) -> list[Path]:
    folder = adhoc_dir()
    if not folder.is_dir():
        return []
    if repos:
        return [p for r in repos if (p := repo_log_path(r)).is_file()]
    return sorted(folder.glob("*.jsonl"))


def _read_counts(
    files: Sequence[Path], cutoff: float
) -> dict[str, collections.Counter[tuple[str, str]]]:
    counts: dict[str, collections.Counter[tuple[str, str]]] = {}
    from agent_ops.jsontypes import loads_object

    for file in files:
        for line in file.read_text(encoding="utf-8").splitlines():
            obj = loads_object(line)
            if obj is None:
                continue
            ts = obj.get("ts")
            cat, sig = obj.get("category"), obj.get("signature")
            if (
                not isinstance(ts, (int, float))
                or float(ts) < cutoff
                or not isinstance(cat, str)
                or not isinstance(sig, str)
            ):
                continue
            raw_repo = obj.get("repo")
            repo_str = raw_repo if isinstance(raw_repo, str) else ""
            counts.setdefault(repo_str, collections.Counter())[(cat, sig)] += 1
    return counts


def scan_adhoc(
    cutoff: float,
    repos: Sequence[Path] | None = None,
    *,
    limit_per_repo: int = 5,
) -> list[str]:
    """Summarize ad-hoc commands recorded since ``cutoff`` per repository."""
    counts = _read_counts(_log_files(repos), cutoff)
    items: list[str] = []
    for repo_str in sorted(counts):
        label = Path(repo_str).name if repo_str else "global"
        suffix = f" (repo: {repo_str})" if repo_str else ""
        ranked = sorted(
            counts[repo_str].items(), key=lambda kv: (-kv[1], kv[0][0], kv[0][1])
        )
        for (cat, sig), count in ranked[:limit_per_repo]:
            items.append(f'adhoc ({label}): {cat} x{count} "{sig}"{suffix}')
    return items

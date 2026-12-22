"""Brief polling, duration parsing, and review verdict checks for ``pipeline``."""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import dispatch_worktree, divisions

if TYPE_CHECKING:
    from collections.abc import Callable

    from agent_ops import briefs
    from agent_ops.dispatch_worktree_store import DispatchWorktree


@dataclass(frozen=True)
class PollConfig:
    """Polling interval, timeout, state root, and time hooks for brief waits."""

    state_dir: Path | None
    poll_interval: float
    timeout_seconds: float
    sleep: Callable[[float], None]
    clock: Callable[[], float]


_DURATION_RE = re.compile(r"^(\d+(?:\.\d+)?)([smhd]?)$", re.IGNORECASE)
_UNITS = {"": 1.0, "s": 1.0, "m": 60.0, "h": 3600.0, "d": 86400.0}
_NEGATIVE_REVIEW_RE = re.compile(
    r"(?:^|\bverdict\s*:\s*)"
    r"(?:fail(?:ed)?|reject(?:ed)?|block(?:ed)?|changes[ _-]requested"
    r"|needs[ _-](?:changes|fix(?:es)?)|do[ _-]not[ _-]merge|not[ _-]ready)\b",
    re.IGNORECASE,
)


def parse_duration_seconds(raw: str) -> float:
    """Parse a positive duration such as ``30s``, ``15m``, ``2h`` or numeric seconds."""
    match = _DURATION_RE.fullmatch(raw.strip())
    if match is None:
        raise ValueError(f"invalid duration {raw!r}; expected e.g. 30s, 15m, or 2h")
    seconds = float(match.group(1)) * _UNITS[match.group(2).lower()]
    if seconds <= 0:
        raise ValueError(f"duration must be positive, got {raw!r}")
    return seconds


def latest_completion_brief(
    dispatch_id: str, division: str, state_dir: Path | None
) -> briefs.Brief | None:
    """Return the newest manual ``info`` or ``blocker`` brief for ``dispatch_id``."""
    for brief in dispatch_worktree.worker_reports(state_dir, division):
        if brief.run_id == dispatch_id and brief.severity != "decision":
            return brief
    return None


def poll_completion_brief(
    dispatch_id: str,
    division: str,
    cfg: PollConfig,
) -> briefs.Brief | None:
    """Poll until a manual ``info`` or ``blocker`` brief is filed or timeout expires."""
    deadline = cfg.clock() + cfg.timeout_seconds
    while True:
        found = latest_completion_brief(dispatch_id, division, cfg.state_dir)
        if found is not None:
            return found
        remaining = deadline - cfg.clock()
        if remaining <= 0:
            return None
        cfg.sleep(min(cfg.poll_interval, remaining))


def review_brief_is_clean(brief: briefs.Brief) -> tuple[bool, str]:
    """Return ``(clean, reason)`` for a completed reviewer brief."""
    if brief.severity != "info":
        return (
            False,
            f"Reviewer filed {brief.severity} brief {brief.id}: {brief.title}",
        )
    if _NEGATIVE_REVIEW_RE.search(brief.title.strip()) or _NEGATIVE_REVIEW_RE.search(
        brief.summary.strip()
    ):
        return (
            False,
            f"Reviewer brief {brief.id} reported non-clean verdict: {brief.title}",
        )
    return True, ""


def default_review_kind(builder_kind: str) -> str:
    """Host kind from a different model family than ``builder_kind``."""
    nxt = {"claude": "codex", "codex": "grok", "grok": "claude", "agy": "claude"}
    return nxt.get(builder_kind.strip(), "claude")


class _JsonRow(dict[str, object]):
    """One decoded JSON object, so ``isinstance`` narrows its values."""


def recorded_build(dispatch_id: str, state_dir: Path | None) -> tuple[str, str]:
    """Return ``(task, agent_kind)`` from the dispatch launch record."""
    direct = os.environ.get("AGENT_OPS_STATE_DIR", "").strip()
    root = state_dir or (
        Path(direct).expanduser() if direct else divisions.state_path()
    )
    path = root / "dispatches" / f"{dispatch_id}.json"
    try:
        raw: object = json.loads(
            path.read_text(encoding="utf-8"), object_pairs_hook=_JsonRow
        )
    except (OSError, UnicodeError, ValueError):
        canon = divisions.state_path()
        return recorded_build(dispatch_id, canon) if root != canon else ("", "")
    if not isinstance(raw, _JsonRow):
        return "", ""
    task, kind = raw.get("task"), raw.get("agent_kind")
    return task if isinstance(task, str) else "", kind if isinstance(kind, str) else ""


def build_review_prompt(
    rec: DispatchWorktree,
    commit: str,
    build_brief: briefs.Brief,
    extra_task: str = "",
    *,
    original_task: str = "",
) -> str:
    """Compose a cold-read review brief for one verified build commit."""
    task = original_task.strip() or "(original task was not recorded)"
    contract = (
        "The diff must implement the original task. Checks named in that task must pass. "
        "The build brief is not evidence."
    )
    extra = f"\nExtra instructions: {extra_task.strip()}" if extra_task.strip() else ""
    return (
        f"Original task: {task}\n"
        f"Acceptance contract: {contract}\n"
        "Cold read. Derive the behavior from the diff and the surrounding code "
        "before you read the build brief.\n"
        f"Commit {commit} on branch `{rec.branch}` "
        f"(diff `{rec.base_commit}..{commit}`) from build dispatch `{rec.dispatch_id}`.\n"
        "Inspect the diff, tests, and compliance without editing files. "
        f"Only after that, read build brief {build_brief.id}. "
        'File a manual `info` brief (starting summary with "PASS:") if the commit '
        "is clean and ready to fast-forward merge, or a `blocker` brief if changes "
        f"are required before landing.{extra}"
    )

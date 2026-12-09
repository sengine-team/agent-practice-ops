"""File-backed prompts, handoff paths, and quota-aware overseer model picking."""

from __future__ import annotations

import contextlib
import os
import re
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import quota_select

if TYPE_CHECKING:
    from collections.abc import Mapping

    from agent_ops.commands import Runner

OVERSEE_AGY_MODEL = quota_select.OVERSEE_AGY_MODEL
DIVISION_AGY_MODEL = quota_select.DIVISION_AGY_MODEL
_SLUG_RE = re.compile(r"[^a-z0-9_-]+")


def safe_slug(slug: str) -> str:
    """Normalize ``slug`` to a safe lowercase filename stem."""
    return _SLUG_RE.sub("-", slug.lower()).strip("-") or "prompt"


def state_root(state_dir: Path | None = None) -> Path:
    """Return the active agent-ops state directory."""
    if state_dir is not None:
        return state_dir
    env = os.environ.get("AGENT_OPS_STATE_DIR", "").strip()
    if env:
        return Path(env).expanduser()
    return Path.home() / ".local" / "state" / "agent-ops"


def prompts_dir(state_dir: Path | None = None) -> Path:
    """Return the directory holding file-backed agent prompts and handoffs."""
    return state_root(state_dir) / "prompts"


def handoff_path(slug: str, *, state_dir: Path | None = None) -> Path:
    """Return the deterministic context-handoff file path for ``slug``."""
    return prompts_dir(state_dir) / f"handoff-{safe_slug(slug)}.md"


def atomic_write(target: Path, text: str) -> None:
    """Atomically write ``text`` to ``target`` via a sibling temp file."""
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{target.stem}-", suffix=".tmp", dir=target.parent
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            _ = handle.write(text)
        _ = Path(tmp_name).replace(target)
    except OSError:
        with contextlib.suppress(OSError):
            Path(tmp_name).unlink()
        raise


def write_prompt(slug: str, body: str, *, state_dir: Path | None = None) -> Path:
    """Atomically write ``body`` to ``prompts/<slug>.md`` and return its path."""
    target = prompts_dir(state_dir) / f"{safe_slug(slug)}.md"
    atomic_write(target, body.rstrip() + "\n")
    return target


def prompt_pointer(path: Path) -> str:
    """Return the single-line pane instruction pointing at ``path``."""
    return f"Read {path} and follow it."


def handoff_nudge_text(
    slug: str, *, reason: str = "Session age >= 4h", state_dir: Path | None = None
) -> str:
    """Return the soft-stop handoff nudge sent to a long-running or large-context overseer."""
    dest = handoff_path(slug, state_dir=state_dir)
    return (
        f"{reason}: finish your current step, write a concise handoff to "
        f"{dest} (and record open blockers via `agent-ops brief add`), then stop so "
        "the next rotation replaces you cleanly."
    )


def pick_oversee_host(
    role: str,
    explicit_kind: str | None = None,
    *,
    quota_runner: Runner | None = None,
    use_quota: bool = True,
    environ: Mapping[str, str] | None = None,
) -> tuple[str, tuple[str, ...]]:
    """Choose host kind and model flags for an overseer session."""
    return quota_select.select_host(
        quota_select.SelectContext(
            task="oversee",
            role=role,
            explicit_kind=explicit_kind,
            use_quota=use_quota,
            environ=environ,
            quota_runner=quota_runner,
        )
    )

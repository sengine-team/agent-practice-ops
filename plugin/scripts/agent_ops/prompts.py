"""File-backed prompts, handoff paths, and quota-aware overseer model picking."""

from __future__ import annotations

import os
import re
import shutil
from pathlib import Path

from agent_ops import divisions
from agent_ops.commands import Runner, make_runner
from agent_ops.jsontypes import loads_object

OVERSEE_AGY_MODEL = "gemini-4-hydrogen-high"
DIVISION_AGY_MODEL = "gemini-4-hydrogen-medium"
_VALID_KINDS: frozenset[str] = frozenset({"agy", "claude", "codex", "grok"})
_SLUG_RE = re.compile(r"[^a-z0-9_-]+")


def safe_slug(slug: str) -> str:
    """Normalize ``slug`` to a safe lowercase filename stem."""
    return _SLUG_RE.sub("-", slug.lower()).strip("-") or "prompt"


def state_root(state_dir: Path | None = None) -> Path:
    """Return the active agent-ops state directory."""
    if state_dir is not None:
        return state_dir
    env = os.environ.get("AGENT_OPS_STATE_DIR", "").strip()
    return Path(env).expanduser() if env else Path.home() / ".local/state/agent-ops"


def prompts_dir(state_dir: Path | None = None) -> Path:
    """Return the directory holding file-backed agent prompts and handoffs."""
    return state_root(state_dir) / "prompts"


def handoff_path(slug: str, *, state_dir: Path | None = None) -> Path:
    """Return the deterministic context-handoff file path for ``slug``."""
    return prompts_dir(state_dir) / f"handoff-{safe_slug(slug)}.md"


def atomic_write(target: Path, text: str) -> None:
    """Atomically write ``text`` to ``target`` via a sibling temp file."""
    divisions.atomic_write(target, text)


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


def _default_agy_args(role: str) -> tuple[str, ...]:
    model = OVERSEE_AGY_MODEL if role == "oversee" else DIVISION_AGY_MODEL
    return ("--model", model)


def _model_args_for(kind: str, model: str, role: str) -> tuple[str, ...]:
    if not model:
        return _default_agy_args(role) if kind == "agy" else ()
    flag = "-m" if kind == "codex" else "--model"
    return (flag, model)


def _quota_pick(
    role: str, quota_runner: Runner | None
) -> tuple[str, tuple[str, ...]] | None:
    runner = quota_runner or (
        make_runner("agent-quota") if shutil.which("agent-quota") else None
    )
    if runner is None:
        return None
    res = runner(["pick", "--task", "oversee"])
    data = loads_object(res.stdout) if res.returncode == 0 else None
    raw_kind = (data.get("kind") or data.get("agent")) if data is not None else None
    if not isinstance(raw_kind, str) or raw_kind not in _VALID_KINDS:
        return None
    raw_model = data.get("model") if data is not None else None
    model = raw_model if isinstance(raw_model, str) else ""
    return raw_kind, _model_args_for(raw_kind, model, role)


def pick_oversee_host(
    role: str,
    explicit_kind: str | None = None,
    *,
    quota_runner: Runner | None = None,
    use_quota: bool = False,
) -> tuple[str, tuple[str, ...]]:
    """Choose host kind and model flags for an overseer session."""
    if explicit_kind:
        args = _default_agy_args(role) if explicit_kind == "agy" else ()
        return explicit_kind, args
    if use_quota:
        picked = _quota_pick(role, quota_runner)
        if picked is not None:
            return picked
    return "agy", _default_agy_args(role)

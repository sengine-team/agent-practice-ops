"""File-backed prompts, handoff paths, and quota-aware overseer model picking."""

from __future__ import annotations

import os
import re
import shlex
import time
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import divisions, handoff_carry, oversee_sessions, quota_select
from agent_ops.prompt_snapshot import dispatch_task as dispatch_task
from agent_ops.prompt_snapshot import sync_remote_prompt as sync_remote_prompt
from agent_ops.prompt_snapshot import task_references as task_references

if TYPE_CHECKING:
    from collections.abc import Mapping

    from agent_ops.commands import Runner

OVERSEE_AGY_MODEL = quota_select.OVERSEE_AGY_MODEL
DIVISION_AGY_MODEL = quota_select.DIVISION_AGY_MODEL
_SLUG_RE = re.compile(r"[^a-z0-9_-]+")
_SEV_RANK = {"blocker": 0, "decision": 1, "info": 2}
atomic_write = divisions.atomic_write


def safe_slug(slug: str) -> str:
    return _SLUG_RE.sub("-", slug.lower()).strip("-") or "prompt"


def state_root(
    state_dir: Path | None = None, *, environ: Mapping[str, str] | None = None
) -> Path:
    if state_dir is not None:
        return state_dir
    env = os.environ if environ is None else environ
    if override := env.get("AGENT_OPS_STATE_DIR", "").strip():
        return Path(override).expanduser()
    return divisions.state_path()


def prompts_dir(state_dir: Path | None = None) -> Path:
    return state_root(state_dir) / "prompts"


def handoff_path(slug: str, *, state_dir: Path | None = None) -> Path:
    return prompts_dir(state_dir) / f"handoff-{safe_slug(slug)}.md"


def handoff_ready(
    slug: str, started_at: float | None = None, *, state_dir: Path | None = None
) -> bool:
    path = handoff_path(slug, state_dir=state_dir)
    try:
        st = path.stat()
        ok = st.st_size > 0 and (started_at is None or st.st_mtime > started_at)
        return ok and bool(path.read_text("utf-8", errors="ignore").strip())
    except OSError:
        return False


def current_handoff_ready(
    slug: str, label: str, *, pane_id: str = "", state_dir: Path | None = None
) -> bool:
    """Check that a nonempty note was written during the current leader session."""
    started = oversee_sessions.session_started_at(
        label, pane_id=pane_id, state_dir=state_dir
    )
    return started is not None and handoff_ready(slug, started, state_dir=state_dir)


def leader_handoff_ready(agent: str, *, state_dir: Path | None = None) -> bool:
    """Resolve a standing leader's session label from its canonical agent name."""
    if agent == "oversee":
        return current_handoff_ready(agent, "oversee", state_dir=state_dir)
    if not agent.startswith("ovr-"):
        return False
    div = next(
        (
            d
            for d in divisions.load_divisions().values()
            if divisions.agent_name(d) == agent
        ),
        None,
    )
    label = divisions.workspace_label(div.tag if div is not None else agent[4:])
    return current_handoff_ready(agent, label, state_dir=state_dir)


def archive_handoff(slug: str, *, state_dir: Path | None = None) -> Path | None:
    src = handoff_path(slug, state_dir=state_dir)
    if not src.is_file():
        return None
    dst = src.parent / "archive" / f"{src.stem}-{int(time.time())}{src.suffix}"
    dst.parent.mkdir(parents=True, exist_ok=True)
    try:
        return src.replace(dst)
    except FileNotFoundError:
        return None


def _allowed_divs(div: str) -> set[str] | None:
    if not div:
        return None
    loaded, out = divisions.load_divisions(), {div}
    while add := {n for n, d in loaded.items() if d.parent in out and n not in out}:
        out |= add
    return out


def _open_row(r: Mapping[str, object], allowed: set[str] | None) -> bool:
    ok = r.get("resolved") is None if "resolved" in r else r.get("status") != "resolved"
    return ok and (allowed is None or r.get("division") in allowed)


def open_briefs_prioritized(root: Path, division_name: str) -> list[str]:
    allowed = _allowed_divs(division_name)
    bd, leg = root / "briefs", root / "briefs.json"
    files = sorted(bd.glob("*.json")) if bd.is_dir() else []
    if leg.is_file():
        files.append(leg)
    rows = [
        r for p in files for r in divisions.read_json_list(p) if _open_row(r, allowed)
    ]
    rows.sort(key=lambda r: _SEV_RANK.get(str(r.get("severity") or "decision"), 1))
    return [
        f"[{r.get('severity') or 'decision'}] {r.get('title') or r.get('id') or 'brief'}"
        for r in rows
    ]


def write_prompt(slug: str, body: str, *, state_dir: Path | None = None) -> Path:
    target = prompts_dir(state_dir) / f"{safe_slug(slug)}.md"
    atomic_write(target, body.rstrip() + "\n")
    return target


def prompt_pointer(path: Path) -> str:
    return f"Read {path} and follow it."


def handoff_nudge_text(
    slug: str, *, reason: str = "Session age >= 4h", state_dir: Path | None = None
) -> str:
    dest = handoff_path(slug, state_dir=state_dir)
    return (
        f"{reason}: finish your current step. Write a concise handoff to {dest} "
        f"using a direct file edit or a single `cat > {shlex.quote(str(dest))} <<'HANDOFF'` heredoc. "
        "End the shell command at the closing `HANDOFF` line. "
        "Run any verification in a separate tool call. "
        "Record open blockers via `agent-ops brief add`, then stop so "
        "the next rotation replaces you cleanly. In the note, list delivered "
        "handoffs you have not finished, running dispatches, and active runs. "
        f"Add a `{handoff_carry.SESSION_STATE_HEADING}` section naming everything that ends "
        "with this session, such as background monitors, watches, and scheduled "
        "wakeups, with the command that restarts each one."
    )


def pick_oversee_host(
    role: str,
    explicit_kind: str | None = None,
    *,
    quota_runner: Runner | None = None,
    use_quota: bool = True,
    environ: Mapping[str, str] | None = None,
) -> tuple[str, tuple[str, ...]]:
    args = ("oversee", role, explicit_kind, use_quota)
    ctx = quota_select.SelectContext(*args, environ=environ, quota_runner=quota_runner)
    return quota_select.select_host(ctx)

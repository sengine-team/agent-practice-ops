"""Session persistence and Herdr JSON helpers for interactive `int:*` tabs."""

from __future__ import annotations

import fcntl
import json
import os
import re
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops.interactive_labels import INTERACTIVE_PREFIX as INTERACTIVE_PREFIX
from agent_ops.interactive_labels import is_interactive_label as is_interactive_label
from agent_ops.jsontypes import JsonObject, is_list, loads_object

if TYPE_CHECKING:
    from collections.abc import Sequence

    from agent_ops.commands import Runner

_SLUG_RE = re.compile(r"[^a-z0-9_-]+")
_KEYS = ("division", "workspace_id", "agent", "repo", "mode", "handoff_path")


@dataclass(frozen=True)
class InteractiveSession:
    """Tracked interactive tab metadata stored in ``interactive-sessions.json``."""

    slug: str
    tab_label: str
    division: str
    workspace_id: str
    pane_id: str
    agent: str
    repo: str
    mode: str
    created_at: float
    handoff_path: str
    nudged_at: float | None = None


def normalize_slug(raw: str) -> str:
    """Sanitize ``raw`` to a lowercase ``[a-z0-9_-]`` interactive tab slug."""
    return _SLUG_RE.sub("-", raw.strip().lower()).strip("-_") or "session"


def resolve_state_dir(state_dir: Path | None = None) -> Path:
    if state_dir is not None:
        return state_dir
    direct = os.environ.get("AGENT_OPS_STATE_DIR", "").strip()
    if direct:
        return Path(direct).expanduser()
    xdg = os.environ.get("XDG_STATE_HOME", "").strip()
    base = Path(xdg).expanduser() if xdg else Path.home() / ".local/state"
    return base / "agent-ops"


def handoff_path(
    slug: str, *, state_dir: Path | None = None, kind: str = "int"
) -> Path:
    """Return ``<state_dir>/prompts/handoff-<kind>-<slug>.md``."""
    stem = f"handoff-{kind}-{normalize_slug(slug)}.md"
    return resolve_state_dir(state_dir) / "prompts" / stem


def atomic_write_text(dest: Path, body: str) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", dir=dest.parent, delete=False) as tmp:
        tmp_path = Path(tmp.name)
        _ = tmp.write(body)
    _ = tmp_path.replace(dest)


def str_field(row: JsonObject, key: str) -> str:
    val = row.get(key)
    return val if isinstance(val, str) else ""


def _num(row: JsonObject, key: str) -> float | None:
    val = row.get(key)
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return None
    return float(val)


def _decode(row: JsonObject) -> InteractiveSession | None:
    slug, pane = str_field(row, "slug"), str_field(row, "pane_id")
    ts = _num(row, "created_at")
    if not slug or not pane or ts is None:
        return None
    lbl = str_field(row, "tab_label") or f"{INTERACTIVE_PREFIX}{normalize_slug(slug)}"
    d, w, a, r, m, h = (str_field(row, k) for k in _KEYS)
    nudged = _num(row, "nudged_at")
    return InteractiveSession(slug, lbl, d, w, pane, a, r, m, ts, h, nudged)


def load_sessions(state_dir: Path | None = None) -> list[InteractiveSession]:
    """Load tracked interactive sessions from ``interactive-sessions.json``."""
    target = resolve_state_dir(state_dir) / "interactive-sessions.json"
    if not target.is_file():
        return []
    try:
        text = target.read_text("utf-8")
        raw: object = json.loads(text, object_pairs_hook=JsonObject)
    except (OSError, ValueError):
        return []
    if not is_list(raw):
        return []
    return [s for r in raw if isinstance(r, JsonObject) and (s := _decode(r))]


def save_sessions_locked(
    sessions: Sequence[InteractiveSession], *, state_dir: Path | None = None
) -> None:
    target = resolve_state_dir(state_dir) / "interactive-sessions.json"
    lock = target.parent / f"{target.name}.lock"
    lock.parent.mkdir(parents=True, exist_ok=True)
    with lock.open("a+", encoding="utf-8") as fh:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        try:
            body = json.dumps([asdict(s) for s in sessions], indent=2) + "\n"
            atomic_write_text(target, body)
        finally:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


def record_session(sess: InteractiveSession, *, state_dir: Path | None = None) -> None:
    """Upsert ``sess`` into ``interactive-sessions.json``."""
    old = load_sessions(state_dir)
    pid, lbl = sess.pane_id, sess.tab_label
    kept = [r for r in old if r.pane_id != pid and r.tab_label != lbl]
    kept.append(sess)
    save_sessions_locked(kept, state_dir=state_dir)


def herdr_rows(herdr: Runner, args: Sequence[str], key: str) -> list[JsonObject] | None:
    res = herdr(args)
    if res.returncode != 0:
        return None
    parsed = loads_object(res.stdout)
    result = parsed.get("result") if parsed is not None else None
    rows = result.get(key) if isinstance(result, JsonObject) else None
    return [r for r in rows if isinstance(r, JsonObject)] if is_list(rows) else []


def is_reused_pane(pane: JsonObject, tab: str = "") -> bool:
    lbls = (tab, str_field(pane, "tab_label") or str_field(pane, "label"))
    return any(x and not is_interactive_label(x) for x in lbls)


def is_protected_pane(
    sess: InteractiveSession, pane: JsonObject, live: JsonObject | None, tab: str = ""
) -> bool:
    p_lbl = str_field(pane, "tab_label") or str_field(pane, "label")
    lbls = [x for x in (tab, p_lbl) if x]
    who = (sess.agent, str_field(pane, "name"), str_field(pane, "agent_name"))
    who = (*who, str_field(live, "name")) if live else who
    desk = any(n == "oversee" or n.startswith("ovr-") for n in who)
    ok = bool(lbls) and is_interactive_label(sess.tab_label)
    return not (ok and all(x == sess.tab_label for x in lbls)) or desk

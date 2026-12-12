"""Interactive dispatch tabs (`int:<slug>` inside `<short>:ovr`) and garden scan."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_ops import interactive_store as _store
from agent_ops import interactive_sweep as _sweep
from agent_ops.jsontypes import JsonObject, loads_object

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from agent_ops.commands import Runner

InteractiveSession = _store.InteractiveSession
handoff_path = _store.handoff_path
load_sessions = _store.load_sessions
normalize_slug = _store.normalize_slug
record_session = _store.record_session
sweep_interactive_tabs = _sweep.sweep_interactive_tabs


@dataclass(frozen=True)
class InteractiveSpec:
    """Target parameters for one interactive ``int:<slug>`` dispatch."""

    repo: Path
    division: str
    division_tag: str
    mode: str
    dispatch_id: str
    slug: str
    sidecar_dir: Path | None = None
    workspace_prefix: str = ""

    @property
    def workspace_label(self) -> str:
        return f"{self.workspace_prefix or self.division_tag}:ovr"


def find_workspace_id(herdr: Runner, label: str, *fallbacks: str) -> str | None:
    """Find a workspace by label. Return None if inventory is unavailable."""
    rows = _store.herdr_rows(herdr, ["workspace", "list"], "workspaces")
    if rows is None:
        return None
    matches = {
        _store.str_field(row, "label"): wid
        for row in reversed(rows)
        if (wid := _store.str_field(row, "workspace_id"))
    }
    return next((matches[name] for name in (label, *fallbacks) if name in matches), "")


def pane_root(stdout: str, fallback_ws: str = "") -> tuple[str, str]:
    parsed = loads_object(stdout)
    res = parsed.get("result") if parsed is not None else None
    if not isinstance(res, JsonObject):
        return fallback_ws, ""
    root = res.get("root_pane")
    pane = root if isinstance(root, JsonObject) else JsonObject()
    return _store.str_field(pane, "workspace_id") or _store.str_field(
        res, "workspace_id"
    ) or fallback_ws, _store.str_field(pane, "pane_id")


def created_tab_id(stdout: str) -> str:
    """Return ``tab_id`` from ``tab`` or ``root_pane`` of a Herdr creation reply."""
    parsed = loads_object(stdout)
    res = parsed.get("result") if parsed is not None else None
    if not isinstance(res, JsonObject):
        return ""
    for key in ("tab", "root_pane"):
        node = res.get(key)
        if isinstance(node, JsonObject) and (tid := _store.str_field(node, "tab_id")):
            return tid
    return ""


def label_pane(
    herdr: Runner, stdout: str, pane: str, label: str, *, rename_tab: bool
) -> None:
    """Apply ``label`` to ``pane``, and to its initial tab when ``rename_tab``."""
    if rename_tab and (tab_id := created_tab_id(stdout)):
        _ = herdr(["tab", "rename", tab_id, label])
    if pane:
        _ = herdr(["pane", "rename", pane, label])


def open_interactive_pane(
    herdr: Runner, spec: InteractiveSpec, env_pairs: Sequence[tuple[str, str]] = ()
) -> tuple[str, str, str]:
    """Open ``int:<slug>`` inside ``<short>:ovr``, creating ``<short>:ovr`` if needed."""
    ws_lbl, cwd = spec.workspace_label, str(spec.repo)
    ws_id = find_workspace_id(
        herdr, ws_lbl, f"{spec.division_tag}:ovr", f"ovr:{spec.division_tag}"
    )
    seed_pane = ""
    if not ws_id:
        cmd = ["workspace", "create", "--cwd", cwd, "--label", ws_lbl, "--no-focus"]
        made = herdr(cmd)
        if made.returncode != 0:
            return "", "", f"could not create {ws_lbl}: {made.stderr.strip()}"
        ws_id, seed_pane = pane_root(made.stdout)
        if not ws_id:
            return "", "", f"missing workspace_id for {ws_lbl}"
    slug = normalize_slug(spec.slug)
    lbl = f"int:{slug}"
    extra = (("AGENT_OPS_INTERACTIVE", "1"), ("AGENT_OPS_INTERACTIVE_SLUG", slug))
    env_args = [t for k, v in (*env_pairs, *extra) for t in ("--env", f"{k}={v}")]
    base = ["tab", "create", "--workspace", ws_id, "--cwd", cwd, "--label", lbl]
    tab = herdr([*base, "--no-focus", *env_args])
    if tab.returncode != 0:
        if seed_pane:
            _ = herdr(["pane", "close", seed_pane])
        return "", "", f"could not open {lbl}: {tab.stderr.strip()}"
    out_ws, pid = pane_root(tab.stdout, fallback_ws=ws_id)
    if seed_pane and pid and seed_pane != pid:
        _ = herdr(["pane", "close", seed_pane])
    return out_ws, pid, ""


def interactive_brief(
    spec: InteractiveSpec, task: str, *, state_dir: Path | None = None
) -> str:
    """Render the worker prompt for an interactive ``int:<slug>`` session."""
    slug = normalize_slug(spec.slug)
    lbl, dest = f"int:{slug}", handoff_path(slug, state_dir=state_dir)
    ro = spec.mode in ("investigate", "review")
    note = (
        " Read-only: do not edit files or run destructive commands."
        if ro
        else " Before running heavy build, test, or `just ci` commands when parallel builds may be active, run `wait-for-cpu` (if installed on PATH). Verify changes with `just check` (or repo tests) before finishing."
    )
    sc = f" Sidecar dir: {spec.sidecar_dir}." if spec.sidecar_dir else ""
    return (
        f"You are an interactive `{spec.mode}` session (`{lbl}`) inside `{spec.workspace_label}` "
        f"collaborating with the owner in {spec.repo} (division `{spec.division}`, dispatch `{spec.dispatch_id}`). "
        f"Task: {task.strip()}.{note}{sc} "
        "Whenever you need owner input, use the built-in multiple-choice question tool (`ask_question` in Antigravity / `AskUserQuestion` where available) rather than only plain chat text AND run "
        f'`herdr notification show --sound request --body "<concise question>" "{lbl}"`. '
        f"If idle or nudged before finishing, write unfinished state and next steps to {dest} and stop cleanly."
    )


def notify_owner(herdr: Runner, slug: str, body: str) -> bool:
    """Send a best-effort ``herdr notification show --sound request`` for ``int:<slug>``."""
    summary = " ".join(body.split())[:160] or "Owner input requested"
    lbl = f"int:{normalize_slug(slug)}"
    cmd = ["notification", "show", "--sound", "request", "--body", summary, lbl]
    return herdr(cmd).returncode == 0


def register_interactive(
    herdr: Runner, spec: InteractiveSpec, target: tuple[str, str, str], task: str
) -> InteractiveSession:
    """Record ``(agent, workspace_id, pane_id)`` metadata and ping the owner."""
    agent, ws, pid = target
    slug, now = normalize_slug(spec.slug), time.time()
    dest, r = str(handoff_path(slug)), str(spec.repo)
    sess = InteractiveSession(
        slug, f"int:{slug}", spec.division, ws, pid, agent, r, spec.mode, now, dest
    )
    record_session(sess)
    _ = notify_owner(herdr, slug, task)
    return sess


def scan_unfinished_handoffs(state_dir: Path | None = None) -> list[str]:
    """Return garden findings for non-empty ``prompts/handoff-int-*.md`` files."""
    folder = _store.resolve_state_dir(state_dir) / "prompts"
    findings: list[str] = []
    for path in sorted(folder.glob("handoff-int-*.md")):
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            continue
        lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
        if not lines:
            continue
        slug = path.stem.removeprefix("handoff-int-")
        first = lines[0].lstrip("#").strip()
        summary = f" — {first}" if first and len(first) <= 100 else ""
        findings.append(f"interactive: unfinished handoff {slug} ({path}){summary}")
    return findings

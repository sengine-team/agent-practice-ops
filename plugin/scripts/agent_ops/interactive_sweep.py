"""Cleanup for exited interactive `int:*` tabs and missing panes."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from agent_ops import interactive_store as _st

if TYPE_CHECKING:
    from pathlib import Path

    from agent_ops.commands import Runner
    from agent_ops.jsontypes import JsonObject

_EXITED = frozenset({"exited", "stopped"})


@dataclass(frozen=True)
class SweepResult:
    """Outcome of one ``sweep_interactive_tabs`` pass."""

    closed_panes: tuple[str, ...] = ()
    lines: tuple[str, ...] = ()
    errors: tuple[str, ...] = ()


@dataclass
class _Run:
    herdr: Runner
    panes: dict[str, JsonObject]
    agents: dict[str, JsonObject]
    dry_run: bool
    kept: list[_st.InteractiveSession] = field(default_factory=list)
    closed: list[str] = field(default_factory=list)
    lines: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    changed: bool = False


def _close_tab(run: _Run, sess: _st.InteractiveSession, reason: str) -> None:
    pid, lbl = sess.pane_id, sess.tab_label
    if run.dry_run:
        run.kept.append(sess)
    else:
        res = run.herdr(["pane", "close", pid])
        if res.returncode != 0:
            run.errors.append(f"{pid}: {res.stderr.strip() or res.returncode}")
            run.kept.append(sess)
            return
        run.changed = True
    run.closed.append(pid)
    verb = "would close" if run.dry_run else "closed"
    run.lines.append(f"{verb} {reason} {lbl} ({pid})")


def _sweep_one(run: _Run, sess: _st.InteractiveSession) -> None:
    pane = run.panes.get(sess.pane_id)
    if pane is None:
        run.lines.append(f"pruned missing {sess.tab_label}")
        run.changed = True
        return
    live = run.agents.get(sess.pane_id)
    if _st.is_protected_pane(sess, pane, live):
        run.kept.append(sess)
        return
    foc = pane.get("focused") is True
    live_st = _st.str_field(live, "agent_status") if live else ""
    st = (_st.str_field(pane, "agent_status") or live_st).strip().lower()
    if st in _EXITED and not foc:
        _close_tab(run, sess, "exited")
        return
    run.kept.append(sess)


def sweep_interactive_tabs(
    herdr: Runner,
    *,
    state_dir: Path | None = None,
    dry_run: bool = False,
) -> SweepResult:
    """Close unfocused exited or stopped tabs and prune missing pane records."""
    tracked = _st.load_sessions(state_dir)
    if not tracked:
        return SweepResult()
    p_rows = _st.herdr_rows(herdr, ["pane", "list"], "panes")
    if p_rows is None:
        return SweepResult()
    a_rows = _st.herdr_rows(herdr, ["agent", "list"], "agents") or []
    panes = {pid: r for r in p_rows if (pid := _st.str_field(r, "pane_id"))}
    agents = {pid: r for r in a_rows if (pid := _st.str_field(r, "pane_id"))}
    run = _Run(herdr, panes, agents, dry_run)
    for sess in tracked:
        _sweep_one(run, sess)
    if run.changed and not dry_run:
        _st.save_sessions_locked(run.kept, state_dir=state_dir)
    return SweepResult(tuple(run.closed), tuple(run.lines), tuple(run.errors))

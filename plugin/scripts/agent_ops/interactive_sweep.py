"""2h idle handoff/sleep sweep for interactive `int:*` tabs."""

from __future__ import annotations

import time
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import interactive_store as _st

if TYPE_CHECKING:
    from agent_ops.commands import Runner
    from agent_ops.jsontypes import JsonObject

_IDLE = frozenset({"idle", "done"})
_EXITED = frozenset({"exited", "stopped"})


@dataclass(frozen=True)
class SweepResult:
    """Outcome of one ``sweep_interactive_tabs`` pass."""

    closed_panes: tuple[str, ...] = ()
    nudged: tuple[str, ...] = ()
    lines: tuple[str, ...] = ()
    errors: tuple[str, ...] = ()


@dataclass
class _Run:
    herdr: Runner
    panes: dict[str, JsonObject]
    agents: dict[str, JsonObject]
    moment: float
    dry_run: bool
    kept: list[_st.InteractiveSession] = field(default_factory=list)
    closed: list[str] = field(default_factory=list)
    nudged: list[str] = field(default_factory=list)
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


def _nudge_tab(run: _Run, sess: _st.InteractiveSession, dest: Path) -> None:
    if run.dry_run:
        run.kept.append(sess)
    else:
        msg = f"Idle >= 2h: write unfinished state and next steps to {dest} and stop."
        res = run.herdr(["agent", "prompt", sess.agent, msg])
        if res.returncode != 0:
            run.errors.append(f"{sess.agent}: {res.stderr.strip() or res.returncode}")
            run.kept.append(sess)
            return
        run.kept.append(replace(sess, nudged_at=run.moment))
        run.changed = True
    run.nudged.append(sess.agent)
    verb = "would nudge" if run.dry_run else "nudged"
    run.lines.append(f"{verb} {sess.tab_label}")


def _sweep_idle(run: _Run, sess: _st.InteractiveSession, foc: bool) -> None:
    dest = Path(sess.handoff_path) if sess.handoff_path else _st.handoff_path(sess.slug)
    if dest.is_file() and dest.stat().st_size > 0:
        run.kept.append(sess) if foc else _close_tab(run, sess, "slept")
        return
    if sess.nudged_at is None:
        _nudge_tab(run, sess, dest)
        return
    if run.moment - sess.nudged_at < _st.HANDOFF_GRACE_SECONDS or foc:
        run.kept.append(sess)
        return
    if not run.dry_run:
        stub = f"# Unfinished: {sess.tab_label}\n- Division: {sess.division}\n- Repo: {sess.repo}\n"
        _st.atomic_write_text(dest, stub)
    _close_tab(run, sess, "fallback-slept")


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
    if st in _EXITED:
        run.kept.append(sess) if foc else _close_tab(run, sess, "exited")
        return
    if st in _IDLE and run.moment - sess.created_at >= _st.INTERACTIVE_IDLE_SECONDS:
        _sweep_idle(run, sess, foc)
        return
    run.kept.append(sess)


def sweep_interactive_tabs(
    herdr: Runner,
    *,
    now: float | None = None,
    state_dir: Path | None = None,
    dry_run: bool = False,
) -> SweepResult:
    """Clean exited `int:*` tabs and nudge/sleep `int:*` tabs idle >= 2h."""
    tracked = _st.load_sessions(state_dir)
    if not tracked:
        return SweepResult()
    p_rows = _st.herdr_rows(herdr, ["pane", "list"], "panes")
    if p_rows is None:
        return SweepResult()
    a_rows = _st.herdr_rows(herdr, ["agent", "list"], "agents") or []
    panes = {pid: r for r in p_rows if (pid := _st.str_field(r, "pane_id"))}
    agents = {pid: r for r in a_rows if (pid := _st.str_field(r, "pane_id"))}
    run = _Run(herdr, panes, agents, time.time() if now is None else now, dry_run)
    for sess in tracked:
        _sweep_one(run, sess)
    if run.changed and not dry_run:
        _st.save_sessions_locked(run.kept, state_dir=state_dir)
    return SweepResult(
        tuple(run.closed), tuple(run.nudged), tuple(run.lines), tuple(run.errors)
    )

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
    tabs: dict[str, str]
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


def _is_exited(pane: JsonObject, live: JsonObject | None) -> bool:
    st = _st.str_field(pane, "agent_status").strip().lower()
    if live is not None:
        return (_st.str_field(live, "agent_status").strip().lower() or st) in _EXITED
    no_agent = not st and not _st.str_field(pane, "agent").strip()
    return st in _EXITED or st == "unknown" or no_agent


def _pane_labels(pane: JsonObject, tab: str) -> tuple[str, ...]:
    p_lbl = _st.str_field(pane, "tab_label") or _st.str_field(pane, "label")
    return tuple(filter(None, (tab, p_lbl)))


def _is_protected(
    run: _Run, sess: _st.InteractiveSession, labels: tuple[str, ...]
) -> bool:
    sf, pane = _st.str_field, run.panes[sess.pane_id]
    live = run.agents.get(sess.pane_id)
    who = (sess.agent, sf(pane, "name"), sf(pane, "agent_name"))
    who = (*who, sf(live, "name")) if live else who
    desk = any(n == "oversee" or n.startswith("ovr-") for n in who)
    ok = _st.is_interactive_label(sess.tab_label)
    return desk or not (ok and set(labels) == {sess.tab_label})


def _sweep_one(run: _Run, sess: _st.InteractiveSession) -> None:
    pane = run.panes.get(sess.pane_id)
    tab_lbl = "" if pane is None else run.tabs.get(_st.str_field(pane, "tab_id"), "")
    labels = () if pane is None else _pane_labels(pane, tab_lbl)
    if pane is None or any(not _st.is_interactive_label(x) for x in labels):
        verb = "would prune" if run.dry_run else "pruned"
        why = "missing" if pane is None else "reused"
        run.lines.append(f"{verb} {why} {sess.tab_label}")
        run.changed = True
        return
    if _is_protected(run, sess, labels):
        run.kept.append(sess)
        return
    live = run.agents.get(sess.pane_id)
    if _is_exited(pane, live) and pane.get("focused") is not True:
        _close_tab(run, sess, "exited")
        return
    run.kept.append(sess)


def sweep_interactive_tabs(
    herdr: Runner,
    *,
    state_dir: Path | None = None,
    dry_run: bool = False,
) -> SweepResult:
    """Close unfocused exited tabs and prune missing or reused pane records."""
    tracked = _st.load_sessions(state_dir)
    if not tracked:
        return SweepResult()
    if (
        (p_rows := _st.herdr_rows(herdr, ["pane", "list"], "panes")) is None
        or (a_rows := _st.herdr_rows(herdr, ["agent", "list"], "agents")) is None
        or (t_rows := _st.herdr_rows(herdr, ["tab", "list"], "tabs")) is None
    ):
        return SweepResult()
    sf = _st.str_field
    panes = {pid: r for r in p_rows if (pid := sf(r, "pane_id"))}
    agents = {pid: r for r in a_rows if (pid := sf(r, "pane_id"))}
    tabs = {tid: sf(r, "label") for r in t_rows if (tid := sf(r, "tab_id"))}
    run = _Run(herdr, panes, agents, tabs, dry_run)
    for sess in tracked:
        _sweep_one(run, sess)
    if run.changed and not dry_run:
        _st.save_sessions_locked(run.kept, state_dir=state_dir)
    return SweepResult(tuple(run.closed), tuple(run.lines), tuple(run.errors))

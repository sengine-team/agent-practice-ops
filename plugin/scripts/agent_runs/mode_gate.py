"""Session-bound execution-mode gates and bounded route Stop checks."""

from __future__ import annotations

import re
from pathlib import Path
from typing import TYPE_CHECKING

from agent_runs import claims, integration, units
from agent_runs.decide import Decision
from agent_runs.hosts import HookInput, commits, render, render_block, write_paths
from agent_runs.tiers import Mode, is_read_only_mode, parse_mode

if TYPE_CHECKING:
    from collections.abc import Callable

    from agent_runs.declare import Run
    from agent_runs.runs import SessionState
    from agent_runs.units import Unit

ROUTE_STOP_BLOCKS = 2
_PUSH = re.compile(r"(?:^|[;&|\n])\s*git\b[^\n;&|]*\bpush\b")
_RELEASE = re.compile(
    r"(?:^|[;&|\n])\s*(?:"
    r"git\b[^\n;&|]*\bpush\b[^\n;&|]*(?:--force(?:-with-lease)?|-f\b|--tags\b)"
    r"|git\b[^\n;&|]*\btag\b"
    r"|gh\s+release\b"
    r"|(?:npm|pnpm|yarn|cargo|uv)\s+publish\b"
    r"|twine\s+upload\b"
    r"|gem\s+push\b"
    r"|sudo\b"
    r"|pkexec\b"
    r"|rm\s+(?:-[^\n;&|]*r[^\n;&|]*f|-[^\n;&|]*f[^\n;&|]*r)\s+(?:/(?:\s|$|[;&|])|~(?:/|\s|$|[;&|]))"
    r")"
)
_ALLOWED_PREFIXES: dict[Mode, tuple[str, ...]] = {
    "route": ("docs/plans/", "docs/overnight/"),
    "plan": ("docs/", ".superpowers/"),
    "intake": (
        "docs/intake/",
        "docs/issues/",
        "docs/requirements/",
        "docs/backlog/",
        ".superpowers/",
    ),
}


def _safe_mode(raw: str) -> Mode | None:
    try:
        return parse_mode(raw)
    except ValueError:
        return None


def effective_mode(
    session_id: str,
    session: SessionState,
    run: Run,
    unit: Unit | None = None,
) -> Mode | None:
    """Derive a session's execution mode from recorded state only."""
    if unit is not None:
        return unit.mode
    raw = session.mode or next(
        (m for m, sid in run.mode_sessions.items() if sid == session_id), ""
    )
    return _safe_mode(raw)


def _deny(call: HookInput, text: str) -> str:
    return render(call.host, Decision("pause", reason=text), "PreToolUse")


_ALL_SHELL_RULES: tuple[tuple[Callable[[str], object], str], ...] = (
    (
        _RELEASE.search,
        "Mode `{mode}` may not run blocked release, escalation, or destructive commands.",
    ),
)
_RO_SHELL_RULES: tuple[tuple[Callable[[str], object], str], ...] = (
    *_ALL_SHELL_RULES,
    (_PUSH.search, "Read-only mode `{mode}` may not run `git push`."),
    (commits, "Read-only mode `{mode}` may not run `git commit`."),
)


def _shell_deny(call: HookInput, mode: Mode) -> str:
    if not call.is_shell:
        return ""
    rules = _RO_SHELL_RULES if is_read_only_mode(mode) else _ALL_SHELL_RULES
    for match, tmpl in rules:
        if match(call.command):
            return _deny(call, tmpl.format(mode=mode))
    return ""


def _path_allowed(mode: Mode, rel: str) -> bool:
    prefixes = _ALLOWED_PREFIXES.get(mode)
    if prefixes is None:
        return not is_read_only_mode(mode)
    return not rel.startswith("docs/adr/") and rel.startswith(prefixes)


def _write_deny(call: HookInput, mode: Mode, run: Run) -> str:
    repo = run.units_repo or next(iter(run.repos), "")
    if mode == "build" or not repo:
        return ""
    root = Path(repo).resolve()
    report_path = Path(run.report).resolve() if run.report else None
    for raw in write_paths(call):
        target = (Path(call.cwd) / raw).resolve()
        if target == report_path:
            continue
        if not target.is_relative_to(root):
            if is_read_only_mode(mode):
                return _deny(call, f"Mode `{mode}` may not write `{target}`.")
            continue
        rel = re.sub(r"^\.worktrees/[^/]+/", "", target.relative_to(root).as_posix())
        if not _path_allowed(mode, rel):
            return _deny(call, f"Mode `{mode}` may not write `{rel}` in {root}.")
    return ""


def mode_pre_reply(call: HookInput, mode: Mode | None, run: Run) -> str:
    """Enforce PreToolUse release/publish, git, and non-build write restrictions."""
    if call.name != "PreToolUse" or mode is None:
        return ""
    return _shell_deny(call, mode) or _write_deny(call, mode, run)


def _route_open(run: Run, now: float) -> bool:
    return run.status == "running" and run.draining_since is None and now < run.deadline


def _ready_units(repo: Path, run_id: str, now: float) -> list[str]:
    state = units.plan_state(repo, run_id)
    if (
        claims.live_claims(repo, run_id, now)
        or state.held
        or state.units is None
        or state.approval is None
    ):
        return []
    merged = integration.merged_units(repo, run_id)
    ids = set(units.claimable(state.units, now, state.approval, merged, state.done))
    sha = state.approval.plan_sha
    return [
        u.id
        for u in state.units.units
        if u.id in ids
        and (
            not units.needs_consult(repo, run_id, u, sha)
            or units.consult_satisfied(repo, run_id, u.id, sha)
        )
    ]


def route_stop_reply(
    call: HookInput,
    session_id: str,
    session: SessionState,
    run: Run,
    now: float,
) -> str:
    """Bounded Stop check for ``route`` sessions while ready work remains."""
    if call.name != "Stop" or call.stop_hook_active or not run.units_repo:
        return ""
    if session.route_stop_blocks >= ROUTE_STOP_BLOCKS or not _route_open(run, now):
        return ""
    if effective_mode(session_id, session, run) != "route":
        return ""
    ready = _ready_units(Path(run.units_repo), run.id, now)
    if not ready:
        return ""
    session.route_stop_blocks += 1
    return render_block(
        call.host,
        f"Ready units remain ({', '.join(ready)}). Run `agent-runs spawn {ready[0]}` "
        f"or `agent-runs drain {run.id}` before stopping.",
    )

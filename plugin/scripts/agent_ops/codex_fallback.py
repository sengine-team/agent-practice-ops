"""Start Claude in place of a Codex session that would stop at hook review, and tell the owner.

The owner decided on 2026-12-09 that when Codex hooks are untrusted at launch and cannot be
re-trusted safely, the session starts on Claude and one decision brief lists the untrusted keys.
Launches that hit the same keys while that brief is open reuse it instead of filing another.
"""

from __future__ import annotations

import hashlib
import os
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import briefs, codex_hook_gate, divisions, divisions_match
from agent_ops.jsontypes import JsonObject, loads_object

if TYPE_CHECKING:
    from agent_ops.codex_hook_gate import HookCheck
    from agent_ops.commands import Runner
    from agent_ops.herdr_launch import LaunchOptions

FALLBACK_KIND = "claude"
TITLE = "Codex hooks need review before Codex can start"
NO_FOLDER = "Herdr did not report the pane's folder"


def pane_cwd(runner: Runner, pane: str) -> Path | None:
    """The folder ``pane`` is in, or None when Herdr does not say."""
    raw = loads_object(runner(["pane", "get", pane]).stdout)
    result = raw.get("result") if raw is not None else None
    info = result.get("pane") if isinstance(result, JsonObject) else None
    cwd = info.get("cwd") if isinstance(info, JsonObject) else None
    return Path(cwd) if isinstance(cwd, str) and cwd else None


def check_pane(runner: Runner, pane: str) -> tuple[HookCheck, Path]:
    """Check Codex hook trust for the folder ``pane`` is in; return the check and folder.

    When Herdr does not report the folder, the check fails rather than guess one.
    """
    cwd = pane_cwd(runner, pane)
    if cwd is None:
        return codex_hook_gate.HookCheck(error=f"{NO_FOLDER} ({pane})"), Path.cwd()
    return codex_hook_gate.check_launch_hooks(cwd), cwd


def as_fallback(opts: LaunchOptions, pane: str = "") -> LaunchOptions:
    """``opts`` for Claude, without Codex's own flags, optionally in another pane."""
    return replace(
        opts,
        kind=FALLBACK_KIND,
        extra_args=(),
        pane=pane or opts.pane,
        use_default_agy_model=False,
    )


def _division(cwd: Path) -> str:
    named = os.environ.get("AGENT_OPS_DIVISION", "")
    if named:
        return named
    return divisions_match.resolve_division(cwd, divisions.load_divisions()).name


def _summary(check: HookCheck, cwd: Path) -> str:
    found = (
        f"Could not check Codex hooks: {check.error}."
        if check.error
        else f"Untrusted hook keys: {'; '.join(check.untrusted)}."
    )
    refused = f" Not re-trusted: {'; '.join(check.refused)}." if check.refused else ""
    return (
        f"A Codex session in {cwd} would have stopped at 'Hooks need review', so agent-ops "
        f"did not start it and starts Claude in its place. {found}{refused} To fix: reinstall the plugin so its Codex "
        "cache matches its source and run `agent-ops trust-codex-hooks --plugin "
        "<name@marketplace>`, or review /hooks in Codex. Then resolve this brief. Launches "
        "that hit the same keys reuse this brief while it is open."
    )


def _basis(check: HookCheck, cwd: Path) -> str:
    """What makes two launches the same problem: keys without the folder, or the error kind.

    Project hook keys hold their folder's path, and each dispatch has its own worktree.
    """
    keys = (key.replace(str(cwd), "<folder>") for key in check.untrusted)
    return "\n".join(sorted(keys)) or check.error.partition(":")[0].partition(" (")[0]


def file_brief(
    check: HookCheck, cwd: Path, *, started: bool = True, now: float | None = None
) -> str:
    """File one decision brief per open problem; return a line for the launch result."""
    digest = hashlib.sha256(_basis(check, cwd).encode()).hexdigest()[:8]
    title = f"{TITLE} ({digest})"
    division = _division(cwd)
    with divisions.file_lock(divisions.state_path() / "locks" / "codex-fallback"):
        found = [b for b in briefs.list_briefs(division) if b.title == title]
        if found:
            brief = found[0]
        else:
            item = briefs.BriefInput(
                division, title, _summary(check, cwd), repo=cwd.name
            )
            brief = briefs.add_brief(item, now=now)
    count = (
        f"{len(check.untrusted)} untrusted hook(s)" if check.untrusted else "no check"
    )
    then = "started Claude instead" if started else "Claude did not start either"
    return f"Codex not started ({count}); {then}; see brief {brief.id}"

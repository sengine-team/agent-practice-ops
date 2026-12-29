"""Drain and plan-approval gates for parallel runs."""

from __future__ import annotations

import json
import os
import re
import shlex
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import paths
from agent_ops.decide import Decision, PlanCall, plan_gate
from agent_ops.gates import git_root
from agent_ops.hosts import (
    HookInput,
    allowed_while_held,
    commits,
    drain_chain,
    is_owner_prompt,
    names_store,
    plan_text,
    release_command,
    render,
    save_command,
    write_paths,
)
from agent_ops.runs import log_event
from agent_ops.units import approval_blocker, record_approval, store_dir
from agent_ops.units_codec import approve_phrase

if TYPE_CHECKING:
    from collections.abc import Sequence

    from agent_ops.claims import Claim
    from agent_ops.declare import Run
    from agent_ops.runs import SessionState
    from agent_ops.units import PlanState

_UNSAFE = re.compile(r"[;&|<>`#\n\r]|\$\(")


def is_agent_ops(command: str, subcommand: str) -> bool:
    """Whether a shell command is itself ``agent-ops <subcommand> ...``,
    with nothing chained, piped or substituted around it."""
    if _UNSAFE.search(command):
        return False
    try:
        words = shlex.split(command)
    except ValueError:
        return False
    return (
        len(words) >= 2
        and Path(words[0]).name == "agent-ops"
        and words[1] == subcommand
    )


def _deny(call: HookInput, text: str) -> str:
    return render(call.host, Decision("deny", reason=text), "PreToolUse")


def drain_reply(
    call: HookInput, session: SessionState, run: Run, mine: Claim | None
) -> str | None:
    """A worker's answer while the run drains; None for any other session."""
    if mine is None and not session.held_unit:
        return None
    if mine is not None:
        session.held_unit = mine.unit
    if call.name != "PreToolUse":
        return ""
    if allowed_while_held(call, [run.report]):
        return ""
    if mine is None:
        return _deny(
            call,
            f"Run {run.id} is draining and this session no longer holds unit "
            f"{session.held_unit}. Write what you finished to {run.report} if "
            "you have not, then stop.",
        )
    if call.is_shell:
        if release_command(call.command):
            return ""
        tree = Path(mine.worktree).resolve()
        here = Path(call.cwd).resolve()
        in_tree = here.is_relative_to(tree)
        if (save_command(call.command) and in_tree) or drain_chain(
            call.command, may_save=in_tree
        ):
            return ""
    from agent_ops.fleet import DRAIN_TEXT

    return _deny(call, DRAIN_TEXT)


def _repo_relative(path: str, cwd: str) -> str:
    """A written path relative to its repo root, symlinks resolved; empty
    when it is in no repo."""
    target = (Path(cwd) / path).resolve()
    root = git_root(str(target.parent))
    if not root:
        return ""
    try:
        return target.relative_to(root).as_posix()
    except ValueError:
        return ""


def _stores(repo: Path) -> tuple[Path, ...]:
    """The folders only agent-ops writes: its state folder, and the units
    folder in the repo's git common dir."""
    found = [paths.state_dir().resolve()]
    store = store_dir(repo)
    if store is not None:
        found.append(store)
    return tuple(found)


def _inside(path: str, cwd: str, stores: Sequence[Path]) -> bool:
    target = (Path(cwd) / path).resolve()
    return any(target.is_relative_to(store) for store in stores)


def _owner_plan_prompt(
    call: HookInput,
    session: SessionState,
    state: PlanState,
    run: Run,
    now: float,
) -> str:
    """Record an owner's confirmation of a revised plan; say why when it cannot."""
    typed = (call.prompt or "").strip()
    if state.units is None or typed != approve_phrase(state.units):
        return ""
    if not state.confirmable:
        return _prompt_note(state.held)
    if session.pending_plan_sha != state.units.plan_sha:
        return _prompt_note(
            "The approval was not recorded: this session has not shown the plan. "
            f"Run `agent-ops units init {state.units.plan}` here, then ask the "
            f"owner to type `{typed}` again."
        )
    repo = Path(run.units_repo or "")
    if record_approval(repo, run.id, typed, now, expected=state.units):
        session.pending_plan_sha = ""
        return ""
    why = approval_blocker(repo, run.id, state.units)
    return _prompt_note(f"The approval was not recorded. {why}".strip())


def _prompt_note(text: str) -> str:
    if not text:
        return ""
    note = {"hookEventName": "UserPromptSubmit", "additionalContext": text}
    return json.dumps({"hookSpecificOutput": note})


def plan_step(
    call: HookInput,
    session_id: str,
    session: SessionState,
    run: Run,
    now: float,
    state: PlanState,
) -> str:
    """The approval gate in a run with units (plan 2b)."""
    if run.units_repo is None:
        return ""
    if call.name == "UserPromptSubmit":
        if is_owner_prompt(call.host, call, session.cron_prompts):
            return _owner_plan_prompt(call, session, state, run, now)
        return ""
    if call.name != "PreToolUse":
        return ""
    report = os.path.normpath(run.report)
    written = [
        path
        for path in write_paths(call)
        if os.path.normpath(Path(call.cwd) / path) != report
    ]
    stores = _stores(Path(run.units_repo))
    targets = tuple(_repo_relative(path, call.cwd) for path in written)
    commit = call.is_shell and commits(call.command)
    store = any(_inside(path, call.cwd, stores) for path in written) or (
        call.is_shell
        and names_store(call.command, [str(s) for s in stores], run.report, call.cwd)
    )
    decision = plan_gate(PlanCall(state.held, targets, commit, store))
    if decision.action == "allow":
        return ""
    log_event("plan-gate", run=run.id, session=session_id, tool=call.tool)
    text = plan_text(run.id, decision.reason)
    return render(call.host, Decision("deny", reason=text), "PreToolUse")

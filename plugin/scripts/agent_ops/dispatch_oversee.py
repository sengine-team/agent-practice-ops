"""General Staff (oversee) boundary guardrail for ``agent-ops dispatch``."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from agent_ops import divisions, interactive
from agent_ops.commands import make_runner

if TYPE_CHECKING:
    from collections.abc import Mapping

    from agent_ops.commands import Runner
    from agent_ops.dispatch_worker import DispatchOptions

OVERSEE_SCOPES: tuple[str, ...] = ("cross-division", "triage", "approval-evidence")
_DECISION_OR_BRIEF_RE = re.compile(r"\b[bq]-[0-9a-zA-Z][0-9a-zA-Z-]*\b")


def _check_oversee_scope(opts: DispatchOptions) -> None:
    if opts.oversee_scope not in OVERSEE_SCOPES:
        raise ValueError(f"invalid --oversee-scope {opts.oversee_scope!r}")
    if opts.mode not in ("investigate", "review") or opts.interactive:
        raise ValueError(
            "--oversee-scope requires non-interactive investigate or review mode."
        )
    if opts.oversee_scope == "approval-evidence" and not _DECISION_OR_BRIEF_RE.search(
        opts.task
    ):
        raise ValueError(
            "--oversee-scope approval-evidence requires a decision or brief ID (q-... or b-...) in the task."
        )


def _is_general_staff(herdr: Runner | None, env: Mapping[str, str]) -> bool:
    if (env.get("AGENT_OPS_DIVISION") or env.get("AGENT_RUNS_DIVISION")) not in (
        None,
        "",
        divisions.OVERSEE_DIVISION,
    ):
        return False
    mode = env.get("AGENT_OPS_MODE") or env.get("AGENT_RUNS_MODE")
    if mode not in ("route", "oversee"):
        return False
    workspace = env.get("HERDR_WORKSPACE_ID")
    if not workspace:
        raise ValueError(
            "Could not verify the General Staff workspace (HERDR_WORKSPACE_ID is unset)."
        )
    desk = interactive.find_workspace_id(
        make_runner("herdr") if herdr is None else herdr, "oversee", "oversee-runs"
    )
    if desk is None:
        raise ValueError("Could not verify the General Staff workspace.")
    return workspace == desk


def resolve_dispatch_division(
    opts: DispatchOptions,
    owner: divisions.Division,
    herdr: Runner | None,
    env: Mapping[str, str],
) -> divisions.Division:
    if not _is_general_staff(herdr, env):
        if opts.oversee_scope:
            raise ValueError(
                "--oversee-scope is only valid from General Staff (oversee)."
            )
        return owner
    if opts.oversee_scope:
        _check_oversee_scope(opts)
        return divisions.Division("oversee")
    if owner.standalone:
        if opts.mode in ("investigate", "review") and not opts.interactive:
            return divisions.Division("oversee")
        return owner
    short = owner.short or owner.name
    raise ValueError(
        f"Route {opts.mode} work for {opts.repo} through {divisions.workspace_label(owner)} "
        f"(use `agent-ops handoff add {short} ... && agent-ops handoff deliver`, "
        f"or pass --oversee-scope for cross-division/triage/approval-evidence investigate/review)."
    )


def validate_routed(opts: DispatchOptions, owner: divisions.Division) -> None:
    """Replay a queued Staff request against current repo ownership."""
    if opts.oversee_scope or not owner.standalone:
        _check_oversee_scope(opts)

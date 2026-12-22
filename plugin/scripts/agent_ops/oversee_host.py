"""Choose the engine and model a standing leader starts or rotates on."""

from __future__ import annotations

import contextvars
from typing import TYPE_CHECKING

from agent_ops import (
    divisions,
    leader_resume,
    oversee_sessions,
    prompts,
    quota_host_policy,
    rotate_engine,
)
from agent_ops.commands import drop_unstarted_note, keep_handoff_note, make_runner
from agent_ops.commands import owned_model as owned_model
from agent_ops.oversee_target import OverseeError, OverseeTarget
from agent_ops.oversee_workspace import apply_model, clean_model
from agent_ops.quota_select import (
    QUOTA_SELECT_BIN,
    OverrideError,
    active_override,
    pick_oversee,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from agent_ops import rotate_herdr
    from agent_ops.commands import Runner
    from agent_ops.rotate_policy import Leader

type RotateFn = Callable[..., str]

_AVOID_KIND: contextvars.ContextVar[str] = contextvars.ContextVar(
    "agent_ops_rotate_avoid_kind", default=""
)


def saved_request(requested: tuple[str, str]) -> tuple[str, str]:
    """The engine and model a rotation asked for, dropping a Grok request."""
    kind, model = requested
    grok = kind == "grok" or model.startswith("grok-")
    return ("", "") if grok else (kind, model)


def cached_agy_quota_blocker() -> str:
    """Check the quota selector's cached scores without refreshing collectors."""
    result = make_runner(QUOTA_SELECT_BIN, seconds=8)(
        ["status", "--no-refresh", "--json"]
    )
    return (
        rotate_engine.agy_quota_blocker(result.stdout) if result.returncode == 0 else ""
    )


def rotation_host(
    spec: rotate_herdr.RelaunchSpec, target: OverseeTarget
) -> tuple[str, tuple[str, ...], bool]:
    """Resume a flagless agy conversation, or choose a host as rotation picks."""
    if (conversation := spec.resume_conversation) and spec.avoid_kind != "agy":
        return "agy", ("--conversation", conversation), False
    try:
        kind, extra, fallback = standing_host(
            target,
            spec.explicit_kind or spec.configured_kind or "",
            spec.explicit_model,
            explicit=bool(spec.explicit_kind),
            avoid=spec.avoid_kind,
        )
        return kind, extra, fallback and not spec.explicit_kind
    except OverrideError as exc:
        raise OverseeError(str(exc)) from exc


def standing_host(
    target: OverseeTarget,
    kind: str,
    model: str,
    *,
    explicit: bool = False,
    avoid: str = "",
) -> tuple[str, tuple[str, ...], bool]:
    """Choose a permitted host for a fresh or rotating standing desk."""
    role = "oversee" if target.pin_top else "route"
    model = clean_model(model)
    requested = bool(model)
    if avoid and kind == avoid:
        kind, explicit = "", False
    if (explicit and kind == "grok") or model.startswith("grok-"):
        raise OverseeError("The standing desk pool excludes Grok.")
    pinned = None if explicit else active_override(role)
    if pinned and pinned[0] not in {"grok", avoid}:
        return (
            pinned[0],
            apply_model(*pinned, owned_model(pinned[0], model), role),
            False,
        )
    slot = oversee_sessions.session_starts(
        target.session_label or target.workspace_label
    )
    chosen, extra = pick_oversee(
        role,
        kind,
        slot=slot,
        fixed_model=requested,
        exclude=(avoid,) if avoid else (),
    )
    leader_resume.require_desk_quota(chosen)
    return (
        chosen,
        apply_model(chosen, extra, owned_model(chosen, model), role),
        not requested,
    )


def avoided_kind() -> str:
    """Kind the in-progress quota rotation must not start again."""
    return _AVOID_KIND.get()


def quota_exhaustion(runner: Runner, leader: Leader) -> str:
    """Why a resting desk cannot stay on its provider, or empty when it can."""
    if leader.status == "working":
        return ""
    modal = leader_resume.agy_modal(runner, leader)
    return leader_resume.quota_blocker(leader, modal=modal) or (
        "quota is under the floor"
        if quota_host_policy.cached_under_floor(
            leader.kind,
            None,
            use_quota=True,
            floor=quota_host_policy.DESK_MIN_LEFT_PCT,
        )
        else ""
    )


def rotate_exhausted(
    runner: Runner, leader: Leader, rotate_fn: RotateFn, relaunch: object
) -> str:
    """Rotate a resting exhausted desk, or return empty when it can stay."""
    if hold := leader_resume.cutover_hold(leader):
        return hold
    reason = quota_exhaustion(runner, leader)
    if not reason:
        return ""
    created = write_quota_checkpoint(leader, reason)
    result = _spin(runner, leader, rotate_fn, relaunch, handoff_only=False)
    return drop_unstarted_note(
        created, result, prompts.handoff_path(divisions.agent_name(leader.div_arg))
    )


def finish_handoff(
    runner: Runner, leader: Leader, rotate_fn: RotateFn, relaunch: object
) -> str:
    """Start the replacement, avoiding the exhausted kind when quota blocked it."""
    if reason := quota_exhaustion(runner, leader):
        created = write_quota_checkpoint(leader, reason)
        result = _spin(runner, leader, rotate_fn, relaunch, handoff_only=True)
        return drop_unstarted_note(
            created, result, prompts.handoff_path(divisions.agent_name(leader.div_arg))
        )
    return rotate_fn(runner, leader, relaunch, handoff_only=True)


def write_quota_checkpoint(leader: Leader, reason: str) -> bool:
    """Write a checkpoint from the handoff queue and open briefs when the pane cannot."""
    path = prompts.handoff_path(divisions.agent_name(leader.div_arg))
    if keep_handoff_note(path):
        return False
    division = leader.div.name if leader.div is not None else "oversee"
    handoff_rows = _queue_lines(division)
    brief_rows = [
        f"- {row}"
        for row in prompts.open_briefs_prioritized(
            divisions.state_path(), "" if leader.div is None else division
        )
    ]
    body = "\n".join(
        (
            f"{leader.label} rotated because {reason}.",
            "The pane could not write this checkpoint.",
            "",
            "Open handoffs:",
            *(handoff_rows or ["- none"]),
            "",
            "Open briefs:",
            *(brief_rows or ["- none"]),
            "",
            "Continue these handoffs and briefs on the replacement desk.",
        )
    )
    prompts.atomic_write(path, f"{body}\n")
    return True


def _spin(
    runner: Runner,
    leader: Leader,
    rotate_fn: RotateFn,
    relaunch: object,
    *,
    handoff_only: bool,
) -> str:
    token = _AVOID_KIND.set(leader.kind)
    try:
        return rotate_fn(runner, leader, relaunch, handoff_only=handoff_only)
    finally:
        _AVOID_KIND.reset(token)


def _queue_lines(division: str) -> list[str]:
    root = divisions.state_path() / "handoffs"
    safe = division.replace("/", "_").strip() or "general"
    lines: list[str] = []
    for path in (root / f"{safe}.json", root / "inbox" / f"{safe}.json"):
        for row in divisions.read_json_list(path):
            if row.get("done") is not None:
                continue
            ident = str(row.get("id") or "handoff")
            title = str(row.get("title") or ident)
            lines.append(f"- {ident}: {title}")
    return lines

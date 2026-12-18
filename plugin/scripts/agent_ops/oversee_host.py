"""Choose the engine and model a standing leader starts or rotates on."""

from __future__ import annotations

from typing import TYPE_CHECKING

from agent_ops import oversee_sessions
from agent_ops.oversee_target import OverseeError, OverseeTarget
from agent_ops.oversee_workspace import apply_model, clean_model
from agent_ops.quota_select import OverrideError, active_override, pick_oversee

if TYPE_CHECKING:
    from agent_ops import rotate_herdr


def saved_request(requested: tuple[str, str]) -> tuple[str, str]:
    """The engine and model a rotation asked for, dropping a Grok request."""
    kind, model = requested
    grok = kind == "grok" or model.startswith("grok-")
    return ("", "") if grok else (kind, model)


def rotation_host(
    spec: rotate_herdr.RelaunchSpec, target: OverseeTarget
) -> tuple[str, tuple[str, ...], bool]:
    """Resume a flagless agy conversation, or choose a host as rotation picks."""
    if conversation := spec.resume_conversation:
        return "agy", ("--conversation", conversation), False
    try:
        kind, extra, fallback = standing_host(
            target,
            spec.explicit_kind or spec.configured_kind or "",
            spec.explicit_model,
            explicit=bool(spec.explicit_kind),
        )
        return kind, extra, fallback and not spec.explicit_kind
    except OverrideError as exc:
        raise OverseeError(str(exc)) from exc


def standing_host(
    target: OverseeTarget, kind: str, model: str, *, explicit: bool = False
) -> tuple[str, tuple[str, ...], bool]:
    """Choose a permitted host for a fresh or rotating standing desk."""
    role = "oversee" if target.pin_top else "route"
    model = clean_model(model)
    if (explicit and kind == "grok") or model.startswith("grok-"):
        raise OverseeError("The standing desk pool excludes Grok.")
    pinned = None if explicit else active_override(role)
    if pinned and pinned[0] != "grok":
        return pinned[0], apply_model(*pinned, model, role), False
    slot = oversee_sessions.session_starts(
        target.session_label or target.workspace_label
    )
    chosen, extra = pick_oversee(role, kind, slot=slot, fixed_model=bool(model))
    return chosen, apply_model(chosen, extra, model, role), not model

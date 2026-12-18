"""Start or replace standing leaders through Herdr."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import (
    herdr_launch,
    herdr_trust,
    herdr_verify,
    oversee_sessions,
    prompt_snapshot,
    prompts,
    rotate,
    rotate_herdr,
)
from agent_ops.oversee_target import (
    OverseeError,
    OverseeTarget,
    general_target,
    herdr,
)
from agent_ops.oversee_workspace import (
    apply_model as apply_model,
)
from agent_ops.oversee_workspace import (
    clean_model as clean_model,
)
from agent_ops.oversee_workspace import (
    create_or_reopen as create_or_reopen,
)
from agent_ops.oversee_workspace import (
    find_live_agent as find_live_agent,
)
from agent_ops.oversee_workspace import (
    find_workspace as find_workspace,
)
from agent_ops.plugin_scope_launch import CatalogError, ScopeLaunch, scoped_herdr
from agent_ops.quota_select import (
    OverrideError,
    active_override,
    pick_oversee,
)

if TYPE_CHECKING:
    from agent_ops.commands import Runner


@dataclass(frozen=True)
class LaunchTarget:
    ws_id: str
    pane_id: str
    kind: str
    permissions: str | herdr_launch.PermSpec = herdr_launch.DEFAULT_PERMISSIONS
    target: OverseeTarget | None = None
    extra_args: tuple[str, ...] = ()
    reopen: herdr_verify.Reopen | None = None  # where a stuck Codex leader moves
    allow_host_fallback: bool = True


def launch_agent(spec: LaunchTarget, runner: Runner) -> herdr_verify.VerifiedLaunch:
    """Start a leader; only one past its startup screens gets the prompt and note."""
    target = general_target() if spec.target is None else spec.target
    try:
        launched = _start_leader(spec, target, runner)
    except OverseeError:
        if not spec.allow_host_fallback:
            herdr_launch.close_superseded_panes(runner, [spec.pane_id])
        raise
    _finish_launch(spec, target, launched, runner)
    return launched


def _start_leader(
    spec: LaunchTarget, target: OverseeTarget, runner: Runner
) -> herdr_verify.VerifiedLaunch:
    role = "oversee" if target.pin_top else "route"
    perms = herdr_launch.as_perm_spec(spec.permissions, default_role=role)
    opts = herdr_launch.LaunchOptions(
        target.agent_name,
        spec.kind,
        spec.pane_id,
        spec.extra_args,
        True,
        not spec.extra_args,
        perms,
        allow_host_fallback=spec.allow_host_fallback,
    )
    scope = ScopeLaunch(spec.kind, (), role, Path.cwd(), "oversee", target.agent_name)
    try:
        launched = herdr_verify.start_leader(
            scoped_herdr(runner, scope), opts, spec.reopen, role
        )
    except CatalogError as exc:
        raise OverseeError(str(exc)) from exc
    if launched.error:
        raise OverseeError(launched.error)
    return launched


def _finish_launch(
    spec: LaunchTarget,
    target: OverseeTarget,
    launched: herdr_verify.VerifiedLaunch,
    runner: Runner,
) -> None:
    ws_id, pane_id = herdr_verify.where(launched, spec.ws_id, spec.pane_id)
    token = f"role={target.workspace_label}"
    for tk, tid in (("workspace", ws_id), ("pane", pane_id)):
        _ = runner(
            [tk, "report-metadata", "--source", "agent-ops", "--token", token, tid]
        )
    div = dict(target.env).get("AGENT_OPS_DIVISION", "")
    full = prompt_snapshot.render_oversee_prompt(
        target.agent_name, target.brief, division_name=div, runner=runner
    )
    ptr = prompts.prompt_pointer(prompts.write_prompt(target.agent_name, full))
    started = time.time()
    if not launched.waiting_on_prompt:
        error = herdr_launch.prompt_agent(
            runner, launched.name or target.agent_name, ptr
        )
        if error:
            raise OverseeError(error)
    rotate.record_session_start(
        target.session_label or target.workspace_label, pane_id, now=started
    )
    if not launched.waiting_on_prompt:
        try:
            _ = prompts.archive_handoff(target.agent_name)
        except OSError as exc:
            logging.getLogger(__name__).warning(
                "Could not archive handoff for %s: %s", target.agent_name, exc
            )


def relaunch_in_workspace(
    spec: rotate_herdr.RelaunchSpec, runner: Runner
) -> tuple[str, str]:
    """Start a replacement on the engine rotation picks, or close it, raise, and keep the old one."""
    target = spec.target if isinstance(spec.target, OverseeTarget) else general_target()
    kind, extra, fallback = _rotation_host(spec, target)
    new_ws, pane_id, _ = create_or_reopen(
        spec.ws_id, spec.cwd, runner, target, close_existing=False
    )
    perms = (
        spec.permissions
        if isinstance(spec.permissions, (str, herdr_launch.PermSpec))
        else herdr_launch.DEFAULT_PERMISSIONS
    )
    reopen = _TrackedReopen(
        lambda cwd: create_or_reopen(new_ws, cwd, runner, target, close_existing=False)
    )
    old_pane = ""
    try:
        launch = LaunchTarget(
            new_ws,
            pane_id,
            kind,
            perms,
            target,
            extra,
            reopen,
            allow_host_fallback=fallback,
        )
        launched = _start_leader(launch, target, runner)
        if not launched.ready:
            seen = _screen_tail(runner, launched.name or target.agent_name)
            raise OverseeError(
                f"{launched.kind} at a startup screen; old leader kept{seen}"
            )
        if launched.name:
            old_ws, pane = find_live_agent(runner, target)
            if old_ws == new_ws and pane:
                _ = herdr(["agent", "rename", pane, "--clear"], runner)
                old_pane = pane
            _ = herdr(["agent", "rename", launched.name, target.agent_name], runner)
            launched = replace(launched, name="")
        _finish_launch(launch, target, launched, runner)
    except (OverseeError, OSError) as exc:
        herdr_launch.close_superseded_panes(runner, [pane_id, *reopen.opened])
        if old_pane:
            _ = herdr(["agent", "rename", old_pane, target.agent_name], runner)
        raise OverseeError(str(exc)) from exc
    return _started_label(launched), launched.pane or pane_id


def _screen_tail(runner: Runner, name: str) -> str:
    """The end of the stuck pane's text, kept because the pane is closed next."""
    read = herdr_trust.read_startup_pane(runner, name)
    text = " ".join(read.stdout.split()) if read.returncode == 0 else ""
    return f"; screen: ...{text[-400:]}" if text else ""


def _rotation_host(
    spec: rotate_herdr.RelaunchSpec, target: OverseeTarget
) -> tuple[str, tuple[str, ...], bool]:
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


@dataclass
class _TrackedReopen:
    """A ``Reopen`` that remembers the panes it opened, so a failed launch can close them."""

    open_pane: herdr_verify.Reopen
    opened: list[str] = field(default_factory=list[str])

    def __call__(self, cwd: str) -> tuple[str, str, object]:
        found = self.open_pane(cwd)
        if found[1]:
            self.opened.append(found[1])
        return found


def _started_label(launched: herdr_verify.VerifiedLaunch) -> str:
    """The engine started, followed by why when it replaced Codex."""
    return f"{launched.kind} ({fb})" if (fb := launched.fallback) else launched.kind

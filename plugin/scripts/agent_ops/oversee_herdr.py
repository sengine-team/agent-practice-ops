"""Start or replace standing leaders through Herdr."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import (
    herdr_launch,
    herdr_verify,
    prompt_snapshot,
    prompts,
    rotate,
    rotate_herdr,
)
from agent_ops.commands import make_runner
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
    QUOTA_SELECT_BIN,
    OverrideError,
    active_override,
    pick_oversee,
    pick_via_quota,
)
from agent_ops.rotate_policy import DIVISION_SWITCH_MARGIN, clear_lead

if TYPE_CHECKING:
    from collections.abc import Sequence

    from agent_ops.commands import CommandResult, Runner


@dataclass(frozen=True)
class LaunchTarget:
    """Bundle of workspace, pane, host kind, permissions, and oversee target."""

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
    kind, extra, fallback = _rotation_host(spec, target, runner)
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
            raise OverseeError(f"{launched.kind} at a startup screen; old leader kept")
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


def _rotation_host(
    spec: rotate_herdr.RelaunchSpec, target: OverseeTarget, runner: Runner
) -> tuple[str, tuple[str, ...], bool]:
    role = "oversee" if target.pin_top else "route"
    model = clean_model(spec.explicit_model)
    try:
        pinned = None if spec.explicit_kind else active_override(role)
    except OverrideError as exc:
        raise OverseeError(str(exc)) from exc
    if pinned:
        return pinned[0], apply_model(*pinned, model, role), False
    picked = _quota_rotation(spec, target, role)
    if picked:
        return (*picked, True)
    kind, extra = pick_oversee(
        role,
        spec.explicit_kind or spec.configured_kind or spec.previous_kind,
        herdr=runner,
        division_agent=target.agent_name,
    )
    return (
        kind,
        apply_model(kind, extra, model, role),
        not any((spec.explicit_kind, model)),
    )


def _quota_rotation(
    spec: rotate_herdr.RelaunchSpec, target: OverseeTarget, role: str
) -> tuple[str, tuple[str, ...]] | None:
    """Quota's engine for a leader rotating with no kind named, or None to keep the old one.

    General Staff takes any pick. A division leader needs a clear lead, and Codex needs
    hooks that will not stop it at review in the leader's folder.
    """
    if (
        any(
            (spec.explicit_kind, spec.configured_kind, clean_model(spec.explicit_model))
        )
        or not spec.previous_kind
    ):
        return None
    replies: list[str] = []
    picked = pick_via_quota("oversee", role=role, quota_runner=_recorded(replies))
    if picked is None or target.pin_top:
        return picked
    kind, prev = picked[0], spec.previous_kind
    lead = clear_lead(replies[-1], kind, prev, DIVISION_SWITCH_MARGIN)
    return picked if lead and herdr_verify.codex_ready(kind, spec.cwd) else None


def _recorded(replies: list[str]) -> Runner:
    """A quota-select runner that keeps each reply, so its scores can be read."""
    run = make_runner(QUOTA_SELECT_BIN)

    def call(argv: Sequence[str]) -> CommandResult:
        res = run(argv)
        replies.append(res.stdout)
        return res

    return call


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
    return (
        f"{launched.kind} ({launched.fallback})" if launched.fallback else launched.kind
    )

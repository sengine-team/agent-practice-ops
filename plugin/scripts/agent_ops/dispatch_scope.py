"""Start a placed dispatch worker with its plugin scope, then send its brief."""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

from agent_ops import dispatch_context as dc
from agent_ops import (
    dispatch_worktree,
    herdr_launch,
    interactive,
    offload_local,
    offload_return,
    prompts,
)
from agent_ops.herdr_verify import where
from agent_ops.plugin_scope_launch import CatalogError, ScopeLaunch, scoped_herdr

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

    from agent_ops.commands import Runner
    from agent_ops.dispatch_worker import DispatchOptions, DispatchResult
    from agent_ops.herdr_verify import VerifiedLaunch

    type _Spec = interactive.InteractiveSpec | None
    type _Start = tuple[tuple[str, ...], bool, Path, Mapping[str, str], str, _Spec]


def _sync_remote(
    opts: DispatchOptions, ctx: dc.DispatchContext, res: DispatchResult
) -> tuple[Path, str]:
    note = track_remote(ctx, res.agent, record_as="")
    body = dc.worker_brief(ctx, opts.task, res.kind) + note
    saved = prompts.write_prompt(f"dispatch-{ctx.dispatch_id}", body)
    host = ctx.offload_host
    name, ssh = (host.name, host.ssh_host) if host else ("", "")
    if err := prompts.sync_remote_prompt(name, ssh, saved):
        did = ctx.dispatch_id
        offload_return.record_prompt_blocker(ctx.div.name, ctx.repo.name, did, err)
    return saved, err


def _deliver_brief(
    herdr: Runner,
    ctx: dc.DispatchContext,
    launched: VerifiedLaunch,
    to: tuple[str, str],
) -> str:
    from agent_ops import dispatch_worker as dw

    if ctx.launch_cwd and launched.waiting_on_prompt:
        return "Worker is waiting on a startup prompt; brief not delivered."
    if ctx.launch_cwd:
        return dw.prompt_dispatch(herdr, *to, launched.kind)
    return dw.dispatch_brief(herdr, launched, *to, ctx.dispatch_id)


def _undelivered(
    ctx: dc.DispatchContext, result: DispatchResult, why: str
) -> DispatchResult:
    """Record a launch with no delivered brief as failed and raise a blocker."""
    dc.record_launch(ctx, "", "failed", "", None)
    did = ctx.dispatch_id
    offload_return.record_undelivered(ctx.div.name, ctx.repo.name, did, why)
    return replace(result, error=why, dispatch_id=did)


def _failed_start(
    herdr: Runner,
    ctx: dc.DispatchContext,
    result: DispatchResult,
    launched: VerifiedLaunch,
) -> DispatchResult:
    herdr_launch.close_superseded_panes(herdr, [result.pane])
    if ctx.launch_cwd or launched.error_code == herdr_launch.REPO_TRUST_ERROR:
        return _undelivered(ctx, result, launched.error)
    return replace(result, error=launched.error)


def _left_waiting(
    ctx: dc.DispatchContext, result: DispatchResult, error: str
) -> DispatchResult:
    """Report a started worker whose brief was not delivered; keep its pane."""
    why = (
        f"{error} Pane {result.pane} ({result.agent}) on {ctx.machine or 'local'} was "
        f"left open and {ctx.dispatch_id} is not recorded as active."
    )
    if ctx.launch_cwd:
        why += (
            " After delivering the brief by hand, collect the work with"
            f" `agent-ops offload return {ctx.dispatch_id}`."
        )
    return replace(_undelivered(ctx, result, why), undelivered=True)


def _remote_hook_error(ctx: dc.DispatchContext, kind: str, cwd: Path) -> str:
    if ctx.launch_cwd and kind == "codex":
        return offload_local.remote_codex_hook_error(ctx.offload_host, cwd)
    return ""


def start_and_brief(
    opts: DispatchOptions,
    ctx: dc.DispatchContext,
    herdr: Runner,
    result: DispatchResult,
    start: _Start,
) -> DispatchResult:
    """Start the placed worker under its plugin scope and send its brief."""
    from agent_ops import dispatch_worker

    extra, fallback, cwd, env, pick, int_spec = start
    saved, copy_err = _sync_remote(opts, ctx, result) if ctx.launch_cwd else (None, "")
    if copy_err:
        dc.record_launch(ctx, "", "failed", "", None)
        herdr_launch.close_superseded_panes(herdr, [result.pane])
        return replace(result, error=copy_err, dispatch_id=ctx.dispatch_id)
    s_args = (result.kind, extra, opts.mode, ctx.repo, opts.profile, ctx.dispatch_id)
    scope = ScopeLaunch(*s_args, bool(ctx.launch_cwd), env)
    role = dispatch_worker.perm_role(opts.mode)
    perms = herdr_launch.as_perm_spec(opts.permissions, default_role=role)
    base = (result.agent, result.kind, result.pane, extra, True, True, perms)
    l_opts = herdr_launch.LaunchOptions(
        *base, allow_host_fallback=fallback, quota_hints=(opts.strength, opts.effort)
    )
    pre_trust = (
        offload_local.preapprove_remote_trust(ctx.offload_host, result.kind, cwd)
        if ctx.launch_cwd
        else dispatch_worktree.preapprove_folder_trust(result.kind, cwd, environ=env)
    )
    if error := _remote_hook_error(ctx, result.kind, cwd):
        dc.record_launch(ctx, "", "failed", "", None)
        herdr_launch.close_superseded_panes(herdr, [result.pane])
        return replace(result, error=error, dispatch_id=ctx.dispatch_id)
    try:
        launched = dispatch_worker.start_agent_verified(
            scoped_herdr(herdr, scope),
            l_opts,
            lambda _c: dc.open_pane(herdr, ctx),
            (pick, "", not ctx.launch_cwd),
        )
    except CatalogError as exc:
        herdr_launch.close_superseded_panes(herdr, [result.pane])
        return replace(result, error=str(exc))
    who, chosen = launched.name or result.agent, launched.kind
    ws_id, pane = where(launched, result.workspace, result.pane)
    result = replace(result, agent=who, workspace=ws_id, pane=pane, kind=chosen)
    if launched.error:
        return _failed_start(herdr, ctx, result, launched)
    dc.record_launch(ctx, who, chosen, pane, launched.model)
    if ctx.launch_cwd:
        _ = track_remote(ctx, who, record_as="undelivered")
    else:
        body = dc.worker_brief(ctx, opts.task, chosen)
        saved = prompts.write_prompt(f"dispatch-{ctx.dispatch_id}", body)
    assert saved is not None
    brief = prompts.prompt_pointer(saved)
    prompt_err = _deliver_brief(herdr, ctx, launched, (who, brief))
    if int_spec is not None:
        reg = interactive.register_interactive
        _ = reg(herdr, int_spec, (who, ws_id, pane), opts.task)
    trusted = (pre_trust and chosen == l_opts.kind) or launched.trust_approved
    result = replace(result, trust_approved=trusted)
    if prompt_err:
        return _left_waiting(ctx, replace(result, brief=brief), prompt_err)
    if ctx.launch_cwd:
        _ = track_remote(ctx, who)
    return replace(
        result,
        waiting_on_prompt=launched.waiting_on_prompt,
        brief=brief,
        fallback=launched.fallback,
        model=launched.model,
        dispatch_id=ctx.dispatch_id,
    )


def track_remote(
    ctx: dc.DispatchContext, agent: str, *, record_as: str = "active"
) -> str:
    """Track a remote launch here so its briefs and branch come back; return its note."""
    host = ctx.offload_host
    if host is None or not ctx.launch_cwd:
        return ""
    ids = (ctx.dispatch_id, ctx.div.name, str(ctx.repo), ctx.mode)
    loc = (host.name, host.ssh_host, ctx.launch_cwd, agent)
    plan = (ctx.scope, ctx.design, ctx.base_commit)
    return offload_return.track_launch(
        ids, loc, ctx.task, record_as=record_as, plan=plan
    )

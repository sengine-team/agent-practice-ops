"""Start a placed dispatch worker with its plugin scope, then send its brief."""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

from agent_ops import dispatch_context as dc
from agent_ops import (
    dispatch_release,
    dispatch_worktree,
    herdr_launch,
    interactive,
    offload_local,
    offload_return,
    prompts,
)
from agent_ops.herdr_verify import where
from agent_ops.plugin_scope_launch import CatalogError, ScopeLaunch, scope_launch_args

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

    from agent_ops.commands import CommandResult, Runner
    from agent_ops.dispatch_worker import DispatchOptions, DispatchResult
    from agent_ops.herdr_verify import VerifiedLaunch

    type _Spec = interactive.InteractiveSpec | None
    type _Start = tuple[tuple[str, ...], bool, Path, Mapping[str, str], str, _Spec]


def _scoped_herdr(herdr: Runner, scope: ScopeLaunch) -> Runner:
    def run(argv: Sequence[str]) -> CommandResult:
        args = list(argv)
        if args[:2] != ["agent", "start"] or "--kind" not in args:
            return herdr(args)
        kind = args[args.index("--kind") + 1]
        split = args.index("--") if "--" in args else len(args)
        try:
            req = replace(scope, kind=kind, extra=tuple(args[split + 1 :]))
            extra = scope_launch_args(req)
        except CatalogError:
            if "--pane" in args:
                _ = herdr(["pane", "close", args[args.index("--pane") + 1]])
            raise
        return herdr([*args[:split], "--", *extra] if extra else args[:split])

    return run


def _sync_remote(
    opts: DispatchOptions, ctx: dc.DispatchContext, res: DispatchResult
) -> tuple[Path, str]:
    note = track_remote(ctx, res.agent, save=False)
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
        return ""
    if ctx.launch_cwd:
        return dw.prompt_dispatch(herdr, *to, launched.kind)
    return dw.dispatch_brief(herdr, launched, *to, ctx.dispatch_id)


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
        herdr_launch.close_superseded_panes(herdr, [result.pane])
        return replace(result, error=copy_err, dispatch_id=ctx.dispatch_id)
    s_args = (result.kind, extra, opts.mode, ctx.repo, opts.profile, ctx.dispatch_id)
    scope = ScopeLaunch(*s_args, bool(ctx.launch_cwd), env)
    role = dispatch_release.perm_role(opts.mode)
    perms = herdr_launch.as_perm_spec(opts.permissions, default_role=role)
    base = (result.agent, result.kind, result.pane, extra, True, True, perms)
    l_opts = herdr_launch.LaunchOptions(*base, allow_host_fallback=fallback)
    pre_trust = (
        offload_local.preapprove_remote_trust(ctx.offload_host, result.kind, cwd)
        if ctx.launch_cwd
        else dispatch_worktree.preapprove_folder_trust(result.kind, cwd, environ=env)
    )
    try:
        launched = dispatch_worker.start_agent_verified(
            _scoped_herdr(herdr, scope),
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
        herdr_launch.close_superseded_panes(herdr, [pane])
        return replace(result, error=launched.error)
    dc.record_launch(ctx, who, chosen, pane, launched.model)
    if ctx.launch_cwd:
        _ = track_remote(ctx, who)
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
    return replace(
        result,
        waiting_on_prompt=launched.waiting_on_prompt and not prompt_err,
        trust_approved=trusted,
        brief=brief,
        error=prompt_err,
        fallback=launched.fallback,
        model=launched.model,
        dispatch_id=ctx.dispatch_id,
    )


def track_remote(ctx: dc.DispatchContext, agent: str, *, save: bool = True) -> str:
    """Track a remote launch here so its briefs and branch come back; return its note."""
    host = ctx.offload_host
    if host is None or not ctx.launch_cwd:
        return ""
    ids = (ctx.dispatch_id, ctx.div.name, str(ctx.repo), ctx.mode)
    loc = (host.name, host.ssh_host, ctx.launch_cwd, agent)
    return offload_return.track_launch(ids, loc, ctx.task, save=save)

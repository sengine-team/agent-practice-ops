"""Start a placed dispatch worker with its plugin scope, then send its brief."""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

from agent_ops import (
    dispatch_context,
    dispatch_release,
    dispatch_worktree,
    herdr_launch,
    interactive,
    offload_local,
    offload_return,
    plugin_scope_launch,
    prompts,
)
from agent_ops.herdr_verify import where

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

    from agent_ops.commands import CommandResult, Runner
    from agent_ops.dispatch_worker import DispatchOptions, DispatchResult


def _scoped_herdr(herdr: Runner, scope: plugin_scope_launch.ScopeLaunch) -> Runner:
    def run(argv: Sequence[str]) -> CommandResult:
        args = list(argv)
        if args[:2] != ["agent", "start"] or "--kind" not in args:
            return herdr(args)
        kind = args[args.index("--kind") + 1]
        split = args.index("--") if "--" in args else len(args)
        try:
            extra = plugin_scope_launch.scope_launch_args(
                replace(scope, kind=kind, extra=tuple(args[split + 1 :]))
            )
        except plugin_scope_launch.CatalogError:
            if "--pane" in args:
                _ = herdr(["pane", "close", args[args.index("--pane") + 1]])
            raise
        return herdr([*args[:split], "--", *extra] if extra else args[:split])

    return run


def start_and_brief(
    opts: DispatchOptions,
    ctx: dispatch_context.DispatchContext,
    herdr: Runner,
    result: DispatchResult,
    start: tuple[
        tuple[str, ...],
        bool,
        Path,
        Mapping[str, str],
        str,
        interactive.InteractiveSpec | None,
    ],
) -> DispatchResult:
    """Start the placed worker under its plugin scope and send its brief."""
    from agent_ops import dispatch_worker

    extra, fallback, cwd, env, pick, int_spec = start
    scope = plugin_scope_launch.ScopeLaunch(
        kind=result.kind,
        extra=extra,
        mode=opts.mode,
        repo=ctx.repo,
        profile=opts.profile,
        dispatch_id=ctx.dispatch_id,
        remote=bool(ctx.launch_cwd),
        environ=env,
    )
    perms = herdr_launch.as_perm_spec(
        opts.permissions, default_role=dispatch_release.perm_role(opts.mode)
    )
    l_opts = herdr_launch.LaunchOptions(
        result.agent,
        result.kind,
        result.pane,
        extra,
        True,
        True,
        perms,
        allow_host_fallback=fallback,
    )
    pre_trust = (
        offload_local.preapprove_remote_trust(ctx.offload_host, result.kind, cwd)
        if ctx.launch_cwd
        else dispatch_worktree.preapprove_folder_trust(result.kind, cwd, environ=env)
    )
    try:
        launched = dispatch_worker.start_agent_verified(
            _scoped_herdr(herdr, scope),
            l_opts,
            lambda _c: dispatch_context.open_pane(herdr, ctx),
            (pick, "", not ctx.launch_cwd),
        )
    except plugin_scope_launch.CatalogError as exc:
        herdr_launch.close_superseded_panes(herdr, [result.pane])
        return replace(result, error=str(exc))
    who, chosen = launched.name or result.agent, launched.kind
    ws_id, pane = where(launched, result.workspace, result.pane)
    result = replace(result, agent=who, workspace=ws_id, pane=pane, kind=chosen)
    if launched.error:
        herdr_launch.close_superseded_panes(herdr, [pane])
        return replace(result, error=launched.error)
    dispatch_context.record_launch(ctx, who, chosen, pane, launched.model)
    body = dispatch_context.worker_brief(ctx, opts.task, chosen) + track_remote(
        ctx, who
    )
    saved = prompts.write_prompt(f"dispatch-{ctx.dispatch_id}", body)
    brief = body if ctx.launch_cwd else prompts.prompt_pointer(saved)
    prompt_err = ""
    if not (ctx.launch_cwd and launched.waiting_on_prompt):
        prompt_err = (
            dispatch_worker.prompt_dispatch(herdr, who, brief, chosen)
            if ctx.launch_cwd
            else dispatch_worker.dispatch_brief(
                herdr, launched, who, brief, ctx.dispatch_id
            )
        )
    if int_spec is not None:
        _ = interactive.register_interactive(
            herdr, int_spec, (who, ws_id, pane), opts.task
        )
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


def track_remote(ctx: dispatch_context.DispatchContext, agent: str) -> str:
    """Track a remote launch here so its briefs and branch come back; return its note."""
    host = ctx.offload_host
    if host is None or not ctx.launch_cwd:
        return ""
    ids = (ctx.dispatch_id, ctx.div.name, str(ctx.repo), ctx.mode)
    where = (host.name, host.ssh_host, ctx.launch_cwd, agent)
    return offload_return.track_launch(ids, where, ctx.task)

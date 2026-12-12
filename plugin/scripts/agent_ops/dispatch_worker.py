"""One-command worker dispatch (`agent-ops dispatch`) for standing overseers."""

from __future__ import annotations

import os
import secrets
import time
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Literal, get_args

from agent_ops import (
    dispatch_context,
    dispatch_release,
    dispatch_worktree,
    divisions,
    divisions_match,
    herdr_launch,
    interactive,
    prompts,
    quota_select,
    sidecars,
    wake,
    worker_models,
)
from agent_ops.commands import Runner, make_runner
from agent_ops.dispatch_context import FILE_OUTPUT as FILE_OUTPUT
from agent_ops.dispatch_release import add_release_flags as add_release_flags
from agent_ops.herdr_verify import prompt_dispatch, start_agent_verified, where

if TYPE_CHECKING:
    import argparse
    from collections.abc import Callable, Mapping

    from agent_ops.herdr_verify import VerifiedLaunch

DispatchMode = Literal["build", "investigate", "review", "garden", "release"]
DISPATCH_MODES: tuple[DispatchMode, ...] = get_args(DispatchMode)
_PROJECTS_ROOT = Path("/mnt/work/projects")
_NAME_MAX = 32
MODEL_HELP = (
    f"Set {worker_models.CODEX_MODELS_ENV} to a comma-separated list for Codex workers "
    f"(default: {worker_models.DEFAULT_CODEX_MODELS}). An empty list uses Codex's default model."
)


@dataclass(frozen=True)
class DispatchOptions:
    """Parameters for dispatching one scoped worker into ``<short>:ao``."""

    repo: str
    task: str
    mode: DispatchMode = "build"
    kind: str = ""
    name: str = ""
    permissions: str | herdr_launch.PermSpec = herdr_launch.DEFAULT_PERMISSIONS
    interactive: bool = False
    release: dispatch_release.ReleaseFlags = dispatch_release.NO_RELEASE
    model: str | None = None
    strength: str = ""
    effort: str = ""


@dataclass(frozen=True)
class DispatchResult:
    """Outcome of dispatching one worker session."""

    agent: str
    repo: Path
    division: str
    workspace: str
    pane: str
    mode: DispatchMode
    kind: str
    waiting_on_prompt: bool = False
    trust_approved: bool = False
    brief: str = ""
    error: str = ""
    fallback: str = ""
    model: str | None = None
    policy_note: str = ""
    dispatch_id: str = ""


def parse_mode(text: str) -> DispatchMode:
    for mode in DISPATCH_MODES:
        if mode == text:
            return mode
    raise ValueError(f"invalid mode {text!r}")


def resolve_repo(raw: str) -> Path:
    candidate = Path(raw).expanduser()
    for path in (candidate, _PROJECTS_ROOT / raw):
        if path.is_dir():
            return path.resolve()
    raise ValueError(f"repository directory not found: {raw!r}")


def _worker_name(repo_name: str, mode: DispatchMode, slug: str) -> str:
    cleaned = interactive.normalize_slug(slug.strip() or f"{mode}-{repo_name}")
    stem = cleaned[: _NAME_MAX - 8].rstrip("-_") or "worker"
    return f"ao-{stem}-{secrets.token_hex(2)}"


def _dispatch_division(
    opts: DispatchOptions,
    owner: divisions.Division,
    herdr: Runner,
    env: Mapping[str, str],
) -> divisions.Division:
    if env.get("AGENT_OPS_DIVISION") or env.get("AGENT_RUNS_DIVISION"):
        return owner
    mode = env.get("AGENT_OPS_MODE") or env.get("AGENT_RUNS_MODE")
    workspace = env.get("HERDR_WORKSPACE_ID")
    if mode not in ("route", "oversee") or not workspace:
        return owner
    desk = interactive.find_workspace_id(herdr, "oversee", "oversee-runs")
    if desk is None:
        raise ValueError("Could not verify the General Staff workspace.")
    if workspace != desk:
        return owner
    if opts.mode in ("investigate", "review") and not opts.interactive:
        return divisions.Division("oversee")
    if not owner.standalone:
        raise ValueError(
            f"Route {opts.mode} work for {opts.repo} through {divisions.workspace_label(owner)}."
        )
    return owner


def _worker_host(
    opts: DispatchOptions, ctx: quota_select.SelectContext
) -> tuple[str, tuple[str, ...], bool]:
    if (not opts.kind or opts.kind == "codex") and worker_models.codex_workers_only():
        return "codex", quota_select.model_args_for("codex", opts.model), False
    if not opts.kind and (pinned := quota_select.active_override(ctx.role)):
        return (*pinned, False)
    kind, extra = quota_select.select_host(ctx)
    flags = worker_models.launch_args(kind, extra, opts.model, ctx.environ)
    return kind, flags, opts.model is None


def _dispatch_brief(
    herdr: Runner, launched: VerifiedLaunch, name: str, brief: str, dispatch_id: str
) -> str:
    if launched.waiting_on_prompt:
        return wake.wake_agent(
            name,
            brief,
            division=f"dispatch:{dispatch_id}",
            opts=wake.WakeOptions(key=f"bootstrap:{dispatch_id}"),
        ).error
    return prompt_dispatch(herdr, name, brief, launched.kind)


def dispatch_worker(
    opts: DispatchOptions,
    *,
    runner: Runner | None = None,
    quota_runner: Runner | None = None,
    environ: Mapping[str, str] | None = None,
) -> DispatchResult:
    """Spawn one scoped worker into ``<short>:ao`` and send its brief."""
    repo = resolve_repo(opts.repo)
    herdr = make_runner("herdr") if runner is None else runner
    owner = divisions_match.resolve_division(repo, divisions.load_divisions())
    env = os.environ if environ is None else environ
    div = _dispatch_division(opts, owner, herdr, env)
    release = dispatch_release.grants_for(opts.mode, repo, opts.release)
    sidecar = sidecars.resolve_sidecar(repo)
    pick = "build" if release else opts.mode
    chosen, extra, fallback = _worker_host(
        opts,
        quota_select.SelectContext(
            pick,
            pick,
            opts.kind,
            not opts.kind,
            environ=env,
            herdr=herdr,
            quota_runner=quota_runner,
            strength=opts.strength,
            effort=opts.effort,
        ),
    )
    policy_note = worker_models.explicit_kind_override_note(opts.kind)
    name = _worker_name(repo.name, opts.mode, opts.name)
    dispatch_id = divisions.make_id("d", time.time())
    wt = dispatch_worktree.for_mode(opts.mode, repo, dispatch_id, div.name, name)
    cwd = Path(wt.worktree) if wt else repo
    int_spec = (
        interactive.InteractiveSpec(
            cwd,
            div.name,
            div.tag,
            opts.mode,
            dispatch_id,
            opts.name or repo.name,
            sidecar.dir if sidecar else None,
            workspace_prefix=div.workspace_prefix,
        )
        if opts.interactive
        else None
    )
    ctx = replace(
        dispatch_context.DispatchContext(
            repo, div, opts.mode, dispatch_id, sidecar, int_spec, wt, release
        ),
        name=opts.name,
        task=opts.task,
    )
    ws_id, pane, open_err = dispatch_context.open_pane(herdr, ctx)
    result = DispatchResult(
        name, repo, div.name, ws_id, pane, opts.mode, chosen, policy_note=policy_note
    )
    if open_err:
        return replace(result, error=open_err)
    perm_role = dispatch_release.perm_role(opts.mode)
    perms = herdr_launch.as_perm_spec(opts.permissions, default_role=perm_role)
    l_opts = herdr_launch.LaunchOptions(
        name, chosen, pane, extra, True, True, perms, allow_host_fallback=fallback
    )
    pre_trust = dispatch_worktree.preapprove_folder_trust(chosen, cwd, environ=env)
    launched = start_agent_verified(
        herdr, l_opts, lambda _c: dispatch_context.open_pane(herdr, ctx), task=pick
    )
    who, chosen = launched.name or name, launched.kind
    ws_id, pane = where(launched, ws_id, pane)
    result = replace(result, agent=who, workspace=ws_id, pane=pane, kind=chosen)
    if launched.error:
        herdr_launch.close_superseded_panes(herdr, [pane])
        return replace(result, error=launched.error)
    dispatch_context.record_launch(ctx, who, chosen, pane, launched.model)
    body = dispatch_context.worker_brief(ctx, opts.task, chosen)
    brief = prompts.prompt_pointer(
        prompts.write_prompt(f"dispatch-{dispatch_id}", body)
    )
    prompt_err = _dispatch_brief(herdr, launched, who, brief, dispatch_id)
    if int_spec is not None:
        _ = interactive.register_interactive(
            herdr, int_spec, (who, ws_id, pane), opts.task
        )
    return replace(
        result,
        waiting_on_prompt=launched.waiting_on_prompt and not prompt_err,
        trust_approved=(pre_trust and chosen == l_opts.kind) or launched.trust_approved,
        brief=brief,
        error=prompt_err,
        fallback=launched.fallback,
        model=launched.model,
        dispatch_id=dispatch_id,
    )


def options_from_args(
    args: argparse.Namespace,
    perm_fn: Callable[[str, int, str | None], herdr_launch.PermSpec],
) -> DispatchOptions:
    """Build worker options from parsed arguments and the permission profile."""
    mode = parse_mode(str(getattr(args, "mode", "build")))
    role = dispatch_release.perm_role(mode)
    override_raw: object = getattr(args, "permissions", None)
    override = override_raw if isinstance(override_raw, str) else None
    model: object = getattr(args, "model", None)
    return DispatchOptions(
        str(getattr(args, "repo", "")),
        str(getattr(args, "task", "")),
        mode,
        str(getattr(args, "kind", None) or ""),
        str(getattr(args, "name", "")),
        perm_fn(role, 1, override),
        bool(getattr(args, "interactive", False)),
        dispatch_release.flags_from_args(args),
        model if isinstance(model, str) else None,
        str(getattr(args, "strength", "") or ""),
        str(getattr(args, "effort", "") or ""),
    )

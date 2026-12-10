"""One-command worker dispatch (`agent-ops dispatch`) for standing overseers."""

from __future__ import annotations

import os
import secrets
import shlex
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal, get_args

from agent_ops import (
    dispatch_release,
    dispatch_worktree,
    divisions,
    divisions_match,
    herdr_launch,
    interactive,
    prompts,
    quota_select,
    sidecars,
    worker_models,
)
from agent_ops.commands import Runner, make_runner
from agent_ops.dispatch_context import (
    DispatchContext,
    open_pane,
    record_launch,
    worker_brief,
)
from agent_ops.herdr_verify import prompt_dispatch, start_agent_verified, where

if TYPE_CHECKING:
    import argparse
    from collections.abc import Callable, Mapping

DispatchMode = Literal["build", "investigate", "review", "garden", "release"]
DISPATCH_MODES: tuple[DispatchMode, ...] = get_args(DispatchMode)
_PROJECTS_ROOT = Path("/mnt/work/projects")
_NAME_MAX = 32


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


def parse_mode(text: str) -> DispatchMode:
    for mode in DISPATCH_MODES:
        if mode == text:
            return mode
    raise ValueError(f"invalid mode {text!r}")


def configure_dispatch_parser(
    cmd: argparse.ArgumentParser, kinds: tuple[str, ...]
) -> None:
    """Register ``agent-ops dispatch`` flags on ``cmd``."""
    _ = cmd.add_argument("repo", help="target repository path or project name")
    _ = cmd.add_argument("task", help="concise task brief for the worker")
    _ = cmd.add_argument("--mode", choices=DISPATCH_MODES, default="build", help="mode")
    _ = cmd.add_argument(
        "--kind", choices=kinds, default=None, help="host kind (auto if omitted)"
    )
    _ = cmd.add_argument("--model", help="native model ID for the selected host")
    cmd.epilog = (
        f"Set {worker_models.CODEX_MODELS_ENV} to a comma-separated list for Codex workers "
        f"(default: {worker_models.DEFAULT_CODEX_MODELS}). "
        "An empty list uses Codex's default model."
    )
    _ = cmd.add_argument("--name", default="", help="optional short worker slug")
    _ = cmd.add_argument("--permissions", choices=herdr_launch.PERMISSION_LEVELS)
    _ = cmd.add_argument("--interactive", action="store_true", help="int:<slug> tab")
    dispatch_release.add_release_flags(cmd)


def resolve_repo(raw: str) -> Path:
    candidate = Path(raw).expanduser()
    if not candidate.is_dir():
        alt = _PROJECTS_ROOT / raw
        if alt.is_dir():
            candidate = alt
    if not candidate.is_dir():
        raise ValueError(f"repository directory not found: {raw!r}")
    return candidate.resolve()


def _worker_name(repo_name: str, mode: DispatchMode, slug: str) -> str:
    cleaned = interactive.normalize_slug(slug.strip() or f"{mode}-{repo_name}")
    return f"ao-{cleaned[: _NAME_MAX - 8]}-{secrets.token_hex(2)}"


def dispatch_worker(
    opts: DispatchOptions,
    *,
    runner: Runner | None = None,
    quota_runner: Runner | None = None,
    environ: Mapping[str, str] | None = None,
) -> DispatchResult:
    """Spawn one scoped worker into ``<short>:ao`` and send its brief."""
    repo = resolve_repo(opts.repo)
    release = dispatch_release.grants_for(opts.mode, repo, opts.release)
    loaded = divisions.load_divisions()
    div = divisions_match.resolve_division(repo, loaded)
    sidecar = sidecars.resolve_sidecar(repo)
    herdr = make_runner("herdr") if runner is None else runner
    pick = "build" if release else opts.mode
    chosen, extra = quota_select.pick_worker(
        pick, opts.kind, environ=environ, herdr=herdr, quota_runner=quota_runner
    )
    extra = worker_models.launch_args(chosen, extra, opts.model, environ)
    name = _worker_name(repo.name, opts.mode, opts.name)
    dispatch_id = divisions.make_id("d", time.time())
    wt = dispatch_worktree.for_mode(opts.mode, repo, dispatch_id, div.name, name)
    sc_dir = sidecar.dir if sidecar else None
    int_spec = (
        interactive.InteractiveSpec(
            Path(wt.worktree) if wt else repo,
            div.name,
            div.tag,
            opts.mode,
            dispatch_id,
            opts.name or repo.name,
            sc_dir,
        )
        if opts.interactive
        else None
    )
    ctx = DispatchContext(
        repo, div, opts.mode, dispatch_id, sidecar, int_spec, wt, release
    )
    ws_id, pane, open_err = open_pane(herdr, ctx)
    if open_err or not pane:
        return DispatchResult(
            name, repo, div.name, ws_id, pane, opts.mode, chosen, error=open_err
        )
    perm_role = dispatch_release.perm_role(opts.mode)
    perms = herdr_launch.as_perm_spec(opts.permissions, default_role=perm_role)
    l_opts = herdr_launch.LaunchOptions(
        name,
        chosen,
        pane,
        extra,
        True,
        True,
        perms,
        allow_host_fallback=opts.model is None,
    )
    launched = start_agent_verified(
        herdr, l_opts, lambda _c: open_pane(herdr, ctx), task=pick
    )
    who, chosen = launched.name or name, launched.kind
    ws_id, pane = where(launched, ws_id, pane)
    if launched.error:
        herdr_launch.close_superseded_panes(herdr, [pane])
        return DispatchResult(
            who, repo, div.name, ws_id, pane, opts.mode, chosen, error=launched.error
        )
    record_launch(ctx, who, chosen, pane, launched.model)
    body = (
        interactive.interactive_brief(int_spec, opts.task)
        if int_spec
        else worker_brief(ctx, opts.task)
    )
    brief = prompts.prompt_pointer(
        prompts.write_prompt(f"dispatch-{dispatch_id}", body)
    )
    prompt_err = (
        "" if launched.waiting_on_prompt else prompt_dispatch(herdr, who, brief, chosen)
    )
    if int_spec is not None:
        _ = interactive.register_interactive(
            herdr, int_spec, (who, ws_id, pane), opts.task
        )
    return DispatchResult(
        who,
        repo,
        div.name,
        ws_id,
        pane,
        opts.mode,
        chosen,
        launched.waiting_on_prompt and not prompt_err,
        launched.trust_approved,
        brief,
        prompt_err,
        launched.fallback,
        launched.model,
    )


def cmd_dispatch_args(
    args: argparse.Namespace,
    perm_fn: Callable[[str, int, str | None], herdr_launch.PermSpec],
) -> int:
    """Build ``DispatchOptions`` from parsed CLI args and run ``cmd_dispatch``."""
    mode = parse_mode(str(getattr(args, "mode", "build")))
    role = dispatch_release.perm_role(mode)
    override_raw: object = getattr(args, "permissions", None)
    override = override_raw if isinstance(override_raw, str) else None
    model: object = getattr(args, "model", None)
    return cmd_dispatch(
        DispatchOptions(
            str(getattr(args, "repo", "")),
            str(getattr(args, "task", "")),
            mode,
            str(getattr(args, "kind", None) or ""),
            str(getattr(args, "name", "")),
            perm_fn(role, 1, override),
            bool(getattr(args, "interactive", False)),
            dispatch_release.flags_from_args(args),
            model if isinstance(model, str) else None,
        )
    )


def cmd_dispatch(opts: DispatchOptions) -> int:
    """CLI entry point for ``agent-ops dispatch``."""
    denied = divisions.require_orchestrator(os.environ)
    if denied is not None:
        _ = sys.stderr.write(f"agent-ops: {denied}\n")
        return 1
    try:
        res = dispatch_worker(opts)
    except ValueError as exc:
        _ = sys.stderr.write(f"agent-ops: {exc}\n")
        return 2
    if res.error:
        _ = sys.stderr.write(f"agent-ops: {res.error}\n")
        return 1
    trust = " (approved folder trust)" if res.trust_approved else ""
    host = f"{res.kind}, {res.model}" if res.model else res.kind
    _ = sys.stdout.write(
        f"dispatched {res.agent} ({host}, {res.mode}) in "
        f"{res.workspace} / {res.pane} for {res.repo.name} "
        f"[division: {res.division}]{trust}{res.fallback and '. ' + res.fallback}\n"
    )
    if res.waiting_on_prompt:
        _ = sys.stdout.write(
            f"Pane {res.pane} ({res.agent}) is waiting on a startup prompt. "
            f"Inspect with `herdr agent read {res.agent} --source visible`; "
            f"approve folder trust with `herdr agent send-keys {res.agent} y enter` (or `enter`), "
            f"escalating hooks/auth prompts to the owner.\n"
            f"Then send the brief: herdr agent prompt {res.agent} {shlex.quote(res.brief)}\n"
        )
    return 0

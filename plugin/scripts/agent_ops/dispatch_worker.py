"""One-command worker dispatch (`agent-ops dispatch`) for standing overseers."""

from __future__ import annotations

import json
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
    pane_tmp,
    prompts,
    quota_select,
    sidecars,
)
from agent_ops.commands import Runner, make_runner
from agent_ops.herdr_verify import start_agent_verified, where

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


@dataclass(frozen=True)
class _DispatchContext:
    repo: Path
    div: divisions.Division
    mode: DispatchMode
    dispatch_id: str
    sidecar: sidecars.Sidecar | None
    int_spec: interactive.InteractiveSpec | None = None
    worktree: dispatch_worktree.DispatchWorktree | None = None
    release: dispatch_release.ReleaseGrants | None = None


def _worker_brief(ctx: _DispatchContext, task: str) -> str:
    readonly_note = (
        dispatch_release.release_note(ctx.release)
        if ctx.release is not None
        else " Read-only investigation/review: do not edit files or run destructive commands."
        if ctx.mode in ("investigate", "review")
        else dispatch_worktree.build_note(ctx.worktree)
    )
    sidecar_note = (
        f" Sidecar dir: {ctx.sidecar.dir} (store plans, notes, and intake files there, "
        "not inside the upstream repo)."
        if ctx.sidecar is not None
        else ""
    )
    loc = ctx.worktree.worktree if ctx.worktree is not None else ctx.repo
    return (
        f"Dispatched `{ctx.mode}` worker `{ctx.dispatch_id}` in {loc} "
        f"(division `{ctx.div.name}`, `{ctx.div.tag}:ovr`). Task: {task.strip()}."
        f"{readonly_note}{sidecar_note} "
        "When done or blocked, record a concise brief for your division with: "
        f"`agent-ops brief add --division {ctx.div.name} --repo {ctx.repo.name} "
        f'--run {ctx.dispatch_id} --severity info|decision|blocker --title "<short>" '
        '--summary "<result>"`.'
    )


def _open_pane(herdr: Runner, ctx: _DispatchContext) -> tuple[str, str, str]:
    ws_label = divisions.worker_workspace_label(ctx.div)
    ws_id = interactive.find_workspace_id(herdr, ws_label)
    tab_label = f"{ctx.repo.name}:{ctx.mode}"
    hook_mode = "research" if ctx.mode == "investigate" else ctx.mode
    cwd = ctx.worktree.worktree if ctx.worktree is not None else str(ctx.repo)
    tmpdir = pane_tmp.allocate(ctx.dispatch_id)
    env_pairs = [
        ("AGENT_OPS_DIVISION", ctx.div.name),
        ("AGENT_RUNS_DIVISION", ctx.div.name),
        ("AGENT_OPS_DISPATCH_ID", ctx.dispatch_id),
        ("AGENT_OPS_REPO", ctx.repo.name),
        ("AGENT_OPS_MODE", hook_mode),
        ("AGENT_RUNS_MODE", hook_mode),
        *dispatch_worktree.worktree_env(ctx.worktree),
        *dispatch_release.release_env(ctx.release),
        *pane_tmp.env_pairs(tmpdir),
    ]
    if ctx.sidecar is not None:
        env_pairs.append(("AGENT_OPS_SIDECAR", str(ctx.sidecar.dir)))
    if ctx.int_spec is not None:
        out_ws, out_pane, err = interactive.open_interactive_pane(
            herdr, ctx.int_spec, env_pairs
        )
        pane_tmp.finalize(out_pane, tmpdir)
        return out_ws, out_pane, err
    env_args = ["--no-focus", *(f for k, v in env_pairs for f in ("--env", f"{k}={v}"))]
    cmd = (
        [
            *("tab", "create", "--workspace", ws_id, "--cwd", cwd),
            *("--label", tab_label, *env_args),
        ]
        if ws_id
        else [
            *("workspace", "create", "--cwd", cwd),
            *("--label", ws_label, *env_args),
        ]
    )
    made = herdr(cmd)
    if made.returncode != 0:
        pane_tmp.release_unused(tmpdir)
        return "", "", f"could not open worker pane: {made.stderr.strip()}"
    root = json.loads(made.stdout or "{}").get("result", {}).get("root_pane", {})
    out_pane = str(root.get("pane_id", ""))
    pane_tmp.finalize(out_pane, tmpdir)
    return str(root.get("workspace_id", ws_id)), out_pane, ""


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
    ctx = _DispatchContext(
        repo, div, opts.mode, dispatch_id, sidecar, int_spec, wt, release
    )
    pick = "build" if release else opts.mode
    chosen, extra = quota_select.pick_worker(
        pick, opts.kind, environ=environ, herdr=herdr, quota_runner=quota_runner
    )
    ws_id, pane, open_err = _open_pane(herdr, ctx)
    if open_err or not pane:
        return DispatchResult(
            name, repo, div.name, ws_id, pane, opts.mode, chosen, error=open_err
        )
    perm_role = dispatch_release.perm_role(opts.mode)
    perms = herdr_launch.as_perm_spec(opts.permissions, default_role=perm_role)
    l_opts = herdr_launch.LaunchOptions(name, chosen, pane, extra, True, True, perms)
    launched = start_agent_verified(
        herdr, l_opts, lambda _c: _open_pane(herdr, ctx), task=pick
    )
    who, chosen = launched.name or name, launched.kind
    ws_id, pane = where(launched, ws_id, pane)
    if launched.error:
        herdr_launch.close_superseded_panes(herdr, [pane])
        return DispatchResult(
            who, repo, div.name, ws_id, pane, opts.mode, chosen, error=launched.error
        )
    body = (
        interactive.interactive_brief(int_spec, opts.task)
        if int_spec
        else _worker_brief(ctx, opts.task)
    )
    brief = prompts.prompt_pointer(
        prompts.write_prompt(f"dispatch-{dispatch_id}", body)
    )
    prompt_err = (
        ""
        if launched.waiting_on_prompt
        else herdr_launch.prompt_agent(herdr, who, brief)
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
    _ = sys.stdout.write(
        f"dispatched {res.agent} ({res.kind}, {res.mode}) in "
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

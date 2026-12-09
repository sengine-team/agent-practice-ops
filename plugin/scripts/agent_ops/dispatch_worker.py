"""One-command worker dispatch (`agent-ops dispatch`) for standing overseers."""

from __future__ import annotations

import json
import os
import re
import secrets
import shlex
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from agent_ops import divisions, divisions_match, herdr_launch, prompts, sidecars
from agent_ops.commands import Runner, make_runner
from agent_ops.jsontypes import JsonObject, is_list, loads_object

if TYPE_CHECKING:
    import argparse
    from collections.abc import Callable

DispatchMode = Literal["build", "investigate", "review", "garden"]
DISPATCH_MODES: tuple[DispatchMode, ...] = ("build", "investigate", "review", "garden")
_PROJECTS_ROOT = Path("/mnt/work/projects")
_SLUG_RE = re.compile(r"[^a-z0-9_-]+")
_NAME_MAX = 32


@dataclass(frozen=True)
class DispatchOptions:
    """Parameters for dispatching one scoped worker into ``agent-ops:<repo>``."""

    repo: str
    task: str
    mode: DispatchMode = "build"
    kind: str = "agy"
    name: str = ""
    permissions: str | herdr_launch.PermSpec = herdr_launch.DEFAULT_PERMISSIONS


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
    _ = cmd.add_argument(
        "--mode",
        choices=DISPATCH_MODES,
        default="build",
        help="worker mode (default: build)",
    )
    _ = cmd.add_argument(
        "--kind",
        choices=kinds,
        default="agy",
        help="host kind (default: agy)",
    )
    _ = cmd.add_argument("--name", default="", help="optional short worker slug")
    _ = cmd.add_argument(
        "--permissions",
        choices=herdr_launch.PERMISSION_LEVELS,
        default=None,
        help="override host tool-permission level",
    )


def _resolve_repo(raw: str) -> Path:
    candidate = Path(raw).expanduser()
    if not candidate.is_dir():
        alt = _PROJECTS_ROOT / raw
        if alt.is_dir():
            candidate = alt
    if not candidate.is_dir():
        raise ValueError(f"repository directory not found: {raw!r}")
    return candidate.resolve()


WORKER_WORKSPACE = "ao"


def _ws_id_for_label(rows: list[object], label: str) -> str:
    for row in rows:
        if isinstance(row, JsonObject) and row.get("label") == label:
            ws_id = row.get("workspace_id")
            if isinstance(ws_id, str) and ws_id:
                return ws_id
    return ""


def _find_worker_workspace(herdr: Runner) -> str:
    listed = herdr(["workspace", "list"])
    if listed.returncode != 0:
        return ""
    parsed = loads_object(listed.stdout)
    res = parsed.get("result") if parsed is not None else None
    rows = res.get("workspaces") if isinstance(res, JsonObject) else None
    if not is_list(rows):
        return ""
    return _ws_id_for_label(rows, WORKER_WORKSPACE)


def _worker_name(repo_name: str, mode: DispatchMode, slug: str) -> str:
    base = slug.strip() or f"{mode}-{repo_name}"
    cleaned = _SLUG_RE.sub("-", base.lower()).strip("-") or "worker"
    suffix = secrets.token_hex(2)
    return f"ao-{cleaned[: _NAME_MAX - 8]}-{suffix}"


@dataclass(frozen=True)
class _DispatchContext:
    repo: Path
    div: divisions.Division
    mode: DispatchMode
    dispatch_id: str
    sidecar: sidecars.Sidecar | None


def _worker_brief(ctx: _DispatchContext, task: str) -> str:
    readonly_note = (
        " Read-only investigation/review: do not edit files or run destructive commands."
        if ctx.mode in ("investigate", "review")
        else " Verify changes with `just check` (or repo tests) before finishing."
    )
    sidecar_note = (
        f" Sidecar dir: {ctx.sidecar.dir} (store plans, notes, and intake files there, "
        "not inside the upstream repo)."
        if ctx.sidecar is not None
        else ""
    )
    return (
        f"Dispatched `{ctx.mode}` worker `{ctx.dispatch_id}` in {ctx.repo} "
        f"(division `{ctx.div.name}`, `ovr:{ctx.div.tag}`). Task: {task.strip()}."
        f"{readonly_note}{sidecar_note} "
        "When done or blocked, record a concise brief for your division with: "
        f"`agent-ops brief add --division {ctx.div.name} --repo {ctx.repo.name} "
        f'--run {ctx.dispatch_id} --severity info|decision|blocker --title "<short>" '
        '--summary "<result>"`.'
    )


def _open_pane(herdr: Runner, ctx: _DispatchContext) -> tuple[str, str, str]:
    ws_id = _find_worker_workspace(herdr)
    tab_label = f"{ctx.repo.name}:{ctx.mode}"
    hook_mode = "research" if ctx.mode == "investigate" else ctx.mode
    env_args = [
        "--no-focus",
        "--env",
        f"AGENT_OPS_DIVISION={ctx.div.name}",
        "--env",
        f"AGENT_RUNS_DIVISION={ctx.div.name}",
        "--env",
        f"AGENT_OPS_DISPATCH_ID={ctx.dispatch_id}",
        "--env",
        f"AGENT_OPS_REPO={ctx.repo.name}",
        "--env",
        f"AGENT_OPS_MODE={hook_mode}",
        "--env",
        f"AGENT_RUNS_MODE={hook_mode}",
    ]
    if ctx.sidecar is not None:
        env_args.extend(["--env", f"AGENT_OPS_SIDECAR={ctx.sidecar.dir}"])
    cmd = (
        [
            *("tab", "create", "--workspace", ws_id, "--cwd", str(ctx.repo)),
            *("--label", tab_label, *env_args),
        ]
        if ws_id
        else [
            *("workspace", "create", "--cwd", str(ctx.repo)),
            *("--label", WORKER_WORKSPACE, *env_args),
        ]
    )
    made = herdr(cmd)
    if made.returncode != 0:
        return "", "", f"could not open worker pane: {made.stderr.strip()}"
    root = json.loads(made.stdout or "{}").get("result", {}).get("root_pane", {})
    return str(root.get("workspace_id", ws_id)), str(root.get("pane_id", "")), ""


def dispatch_worker(
    opts: DispatchOptions, *, runner: Runner | None = None
) -> DispatchResult:
    """Spawn one scoped worker into ``agent-ops:<repo>`` and send its brief."""
    repo = _resolve_repo(opts.repo)
    loaded = divisions.load_divisions()
    div = divisions_match.resolve_division(repo, loaded)
    sidecar = sidecars.resolve_sidecar(repo)
    herdr = make_runner("herdr") if runner is None else runner
    name = _worker_name(repo.name, opts.mode, opts.name)
    dispatch_id = divisions.make_id("d", time.time())
    ctx = _DispatchContext(repo, div, opts.mode, dispatch_id, sidecar)
    ws_id, pane, open_err = _open_pane(herdr, ctx)
    if open_err or not pane:
        return DispatchResult(
            name, repo, div.name, ws_id, pane, opts.mode, opts.kind, error=open_err
        )
    perm_role = "research" if opts.mode in ("investigate", "review") else "build"
    launched = herdr_launch.start_agent(
        herdr,
        herdr_launch.LaunchOptions(
            name=name,
            kind=opts.kind,
            pane=pane,
            approve_trust=True,
            use_default_agy_model=True,
            permissions=herdr_launch.as_perm_spec(
                opts.permissions, default_role=perm_role
            ),
        ),
    )
    actual_name = launched.name or name
    if launched.error:
        return DispatchResult(
            actual_name,
            repo,
            div.name,
            ws_id,
            pane,
            opts.mode,
            opts.kind,
            error=launched.error,
        )
    brief_body = _worker_brief(ctx, opts.task)
    prompt_path = prompts.write_prompt(f"dispatch-{dispatch_id}", brief_body)
    brief = prompts.prompt_pointer(prompt_path)
    if not launched.waiting_on_prompt:
        prompt_err = herdr_launch.prompt_agent(herdr, actual_name, brief)
        if prompt_err:
            return DispatchResult(
                actual_name,
                repo,
                div.name,
                ws_id,
                pane,
                opts.mode,
                opts.kind,
                trust_approved=launched.trust_approved,
                brief=brief,
                error=prompt_err,
            )
    return DispatchResult(
        actual_name,
        repo,
        div.name,
        ws_id,
        pane,
        opts.mode,
        opts.kind,
        waiting_on_prompt=launched.waiting_on_prompt,
        trust_approved=launched.trust_approved,
        brief=brief,
    )


def cmd_dispatch_args(
    args: argparse.Namespace,
    perm_fn: Callable[[str, int, str | None], herdr_launch.PermSpec],
) -> int:
    """Build ``DispatchOptions`` from parsed CLI args and run ``cmd_dispatch``."""
    mode = parse_mode(str(getattr(args, "mode", "build")))
    role = "research" if mode in ("investigate", "review") else "build"
    override_raw: object = getattr(args, "permissions", None)
    override = override_raw if isinstance(override_raw, str) else None
    return cmd_dispatch(
        DispatchOptions(
            str(getattr(args, "repo", "")),
            str(getattr(args, "task", "")),
            mode,
            str(getattr(args, "kind", None) or "agy"),
            str(getattr(args, "name", "")),
            perm_fn(role, 1, override),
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
        f"[division: {res.division}]{trust}\n"
    )
    if res.waiting_on_prompt:
        _ = sys.stdout.write(
            f"Pane {res.pane} is waiting on a startup prompt that only the owner can answer.\n"
            f"After answering it, send the brief with: herdr agent prompt "
            f"{res.agent} {shlex.quote(res.brief)}\n"
        )
    return 0

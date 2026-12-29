"""One-command worker dispatch (`agent-ops dispatch`) for standing overseers."""

from __future__ import annotations

import secrets
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Literal, get_args

from agent_ops import (
    dispatch_launch,
    dispatch_oversee,
    dispatch_release,
    divisions,
    herdr_launch,
    host_pin,
    interactive,
    quota_desks,
    quota_select,
    wake,
    worker_models,
)
from agent_ops.commands import make_runner as make_runner
from agent_ops.commands import owned_optional
from agent_ops.dispatch_context import FILE_OUTPUT as FILE_OUTPUT
from agent_ops.dispatch_offload import add_offload_flags as add_offload_flags
from agent_ops.dispatch_offload import waiting_suffix as waiting_suffix
from agent_ops.dispatch_overlap import add_build_flags as add_build_flags
from agent_ops.dispatch_overlap import (
    validate_build_metadata as validate_build_metadata,
)
from agent_ops.dispatch_release import add_release_flags as add_release_flags
from agent_ops.dispatch_release import perm_role as perm_role
from agent_ops.herdr_verify import prompt_dispatch as prompt_dispatch
from agent_ops.herdr_verify import start_agent_verified as start_agent_verified
from agent_ops.hook_change_files import GRANTABLE
from agent_ops.jsontypes import JsonObject, loads_object
from agent_ops.offload import gpu_need
from agent_ops.projects_root import projects_root

if TYPE_CHECKING:
    import argparse
    from collections.abc import Callable, Mapping

    from agent_ops.commands import Runner
    from agent_ops.herdr_verify import VerifiedLaunch

    PermFn = Callable[[str, int, str | None], herdr_launch.PermSpec]

DispatchMode = Literal["build", "investigate", "review", "garden", "release"]
DISPATCH_MODES: tuple[DispatchMode, ...] = get_args(DispatchMode)
OVERSEE_SCOPES = dispatch_oversee.OVERSEE_SCOPES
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
    machine: str = ""
    workload: str = ""
    gpu: float = 0.0
    dry_run: bool = False
    profile: str = ""
    permissions_override: str = ""
    division: str = ""
    workspace: str = ""
    extra_env: tuple[tuple[str, str], ...] = ()
    hold_reason: str = ""
    supersedes: tuple[str, ...] = ()
    priority: str = ""
    design: str = ""
    scope: str = ""
    design_base: str = ""
    legacy_build: bool = False
    codex_config: tuple[str, ...] = ()
    plan: tuple[str, ...] = ()
    unit: tuple[str, ...] = ()
    write_paths: tuple[str, ...] = ()
    reserved_dispatch: str = ""
    oversee_scope: str = ""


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
    undelivered: bool = False
    trust_approved: bool = False
    brief: str = ""
    error: str = ""
    fallback: str = ""
    model: str | None = None
    policy_note: str = ""
    dispatch_id: str = ""
    dry_run: bool = False
    queued: str = ""
    machine: str = ""

    def receipt(self) -> str:
        """Return the tagged queue or launch identity for a successful request."""
        if self.error or self.dry_run:
            return ""
        if self.queued:
            return f"dispatch-receipt queued {self.queued}\n"
        if self.dispatch_id:
            return f"dispatch-receipt launched {self.dispatch_id}\n"
        return ""


_MODES: dict[str, DispatchMode] = {mode: mode for mode in DISPATCH_MODES}


def parse_mode(text: str) -> DispatchMode:
    if text not in _MODES:
        raise ValueError(f"invalid mode {text!r}")
    return _MODES[text]


def resolve_repo(raw: str) -> Path:
    candidates = (Path(raw).expanduser(), projects_root() / raw)
    path = next(filter(Path.is_dir, candidates), None)
    if path is not None:
        return path.resolve()
    raise ValueError(f"repository directory not found: {raw!r}")


def worker_name(repo_name: str, mode: DispatchMode, slug: str) -> str:
    cleaned = interactive.normalize_slug(slug.strip() or f"{mode}-{repo_name}")
    stem = cleaned[: _NAME_MAX - 8].rstrip("-_") or "worker"
    return f"ao-{stem}-{secrets.token_hex(2)}"


def dispatch_division(
    opts: DispatchOptions,
    owner: divisions.Division,
    herdr: Runner | None,
    env: Mapping[str, str],
) -> divisions.Division:
    return dispatch_oversee.resolve_dispatch_division(opts, owner, herdr, env)


def _opt_str(raw: object) -> str | None:
    return raw.strip() or None if isinstance(raw, str) else None


def _arg_str(args: argparse.Namespace, name: str) -> str:
    return _opt_str(getattr(args, name, None)) or ""


def worker_host(
    opts: DispatchOptions, ctx: quota_select.SelectContext
) -> tuple[str, tuple[str, ...], bool]:
    """Pick the worker host and flags; refuse a model that belongs to another host."""
    kind, args, fallback = _pick_host(opts, ctx)
    quota_desks.require_model_fits(kind, args)
    return quota_desks.with_codex_config((kind, args, fallback), opts.codex_config)


def _pick_host(
    opts: DispatchOptions, ctx: quota_select.SelectContext
) -> tuple[str, tuple[str, ...], bool]:
    model = _opt_str(opts.model)
    requested = model is not None
    if worker_models.codex_pin_applies(opts.kind):
        args = quota_select.model_args_for("codex", model, opts.effort)
        return "codex", args, False
    if not opts.kind and (pinned := ctx.override()):
        if model is None:
            return (*pinned, False)
        args = worker_models.launch_args(*pinned, model, ctx.environ)
        return pinned[0], args, False
    marks = {opts.workspace, *dict(opts.extra_env)}
    if marks & {"chat", divisions.URGENT_LOGIN_WORKSPACE, "AGENT_OPS_CHAT_SUBJECT"}:
        kind, args = quota_select.pick_chat_host(
            opts.kind, model, opts.effort, ctx.quota_runner
        )
        return kind, args, False
    kind, extra = quota_select.select_host(ctx)
    model = owned_optional(kind, model)
    if model is not None:
        extra = quota_select.model_args_for(kind, model, opts.effort, role=ctx.role)
    flags = worker_models.launch_args(
        kind,
        extra,
        model,
        ctx.environ,
        default_effort=None if opts.effort else host_pin.worker_effort,
    )
    return kind, flags, not requested


def dispatch_brief(
    herdr: Runner, launched: VerifiedLaunch, name: str, brief: str, dispatch_id: str
) -> str:
    if not launched.waiting_on_prompt:
        return prompt_dispatch(herdr, name, brief, launched.kind)
    o = wake.WakeOptions(key=f"bootstrap:{dispatch_id}", herdr=herdr)
    return wake.send_worker_message(name, "Deliver dispatch brief", brief, o).error


def require_launch_state(division: str) -> None:
    """Raise before a launch that could not be recorded or reported."""
    from agent_ops import dispatch_worktree

    dispatch_worktree.require_launch_state(division)


def dispatch_worker(
    opts: DispatchOptions,
    *,
    runner: Runner | None = None,
    quota_runner: Runner | None = None,
    environ: Mapping[str, str] | None = None,
) -> DispatchResult:
    """Spawn one scoped worker into ``<short>:ao`` and send its brief."""
    from agent_ops.dispatch_launch import run

    repo = resolve_repo(opts.repo)
    error, base = validate_build_metadata(opts, repo, base=opts.design_base)
    if error:
        return DispatchResult("", repo, "", "", "", opts.mode, opts.kind, error=error)
    return run(
        replace(opts, design_base=base),
        repo,
        runner=runner,
        quota_runner=quota_runner,
        environ=environ,
    )


def options_from_args(args: argparse.Namespace, perm_fn: PermFn) -> DispatchOptions:
    """Build worker options from parsed arguments and the permission profile."""
    mode = parse_mode(str(getattr(args, "mode", "build")))
    override = _opt_str(getattr(args, "permissions", None))
    strength = _arg_str(args, "strength")
    oversee_scope = _arg_str(args, "oversee_scope")
    task = str(getattr(args, "task", ""))
    if oversee_scope and not task.startswith("[oversee-scope:"):
        task = f"[oversee-scope: {oversee_scope}] {task}"
    return DispatchOptions(
        str(getattr(args, "repo", "")),
        task,
        mode,
        _arg_str(args, "kind"),
        str(getattr(args, "name", "")),
        perm_fn(dispatch_release.perm_role(mode), 1, override),
        bool(getattr(args, "interactive", False)),
        dispatch_release.flags_from_args(args),
        _opt_str(getattr(args, "model", None)),
        "fast" if strength == "light" else strength,
        _arg_str(args, "effort"),
        str(getattr(args, "machine", "")),
        str(getattr(args, "workload", "")),
        gpu_need(getattr(args, "gpu", False), getattr(args, "gpu_gib", None)),
        bool(getattr(args, "dry_run", False)),
        _arg_str(args, "profile"),
        override or "",
        hold_reason=_arg_str(args, "hold"),
        supersedes=tuple(getattr(args, "supersedes", ())),
        priority=_arg_str(args, "priority"),
        design=_arg_str(args, "design"),
        scope=_arg_str(args, "scope"),
        codex_config=tuple(getattr(args, "codex_config", ())),
        plan=tuple(getattr(args, "plan", ())),
        unit=tuple(getattr(args, "unit", ())),
        write_paths=(
            *getattr(args, "write_path", ()),
            *(GRANTABLE if getattr(args, "hook_change", False) else ()),
        ),
        oversee_scope=oversee_scope,
    )


def launches(repo: Path, git: Runner) -> dict[str, JsonObject]:
    rows: dict[str, JsonObject] = {}
    for path in (divisions.state_path() / "dispatches").glob("d-*.json"):
        try:
            row = loads_object(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError):
            row = None
        stored = row.get("repo") if row else None
        if not isinstance(stored, str) or (
            (path_repo := Path(stored).resolve()).is_relative_to(repo)
            and dispatch_launch.repo_root(path_repo, git) == repo
        ):
            rows[path.stem] = row or JsonObject()
    return rows


def duplicate_error(opts: DispatchOptions, repo: Path) -> str:
    """Check a task before queueing or launching it."""
    if opts.mode not in ("build", "garden"):
        return "--supersedes requires build or garden mode" if opts.supersedes else ""
    git = dispatch_launch.make_runner("git")
    return dispatch_launch.overlap(opts, dispatch_launch.repo_root(repo, git), git)

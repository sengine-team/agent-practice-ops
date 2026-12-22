from __future__ import annotations

import json
import os
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from agent_ops.divisions_io import atomic_write
from agent_ops.plugin_scope import claude_plugin_map, select_profile
from agent_ops.plugin_scope_catalog import (
    CatalogError,
    claude_catalog,
    codex_catalog,
    state_dir,
)

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

    from agent_ops.commands import CommandResult, Runner

__all__ = ["CatalogError", "ScopeLaunch", "scope_launch_args", "scoped_herdr"]

_GROK_OVERSEE_FLAGS = ("--no-memory", "--no-subagents")


@dataclass(frozen=True)
class ScopeLaunch:
    kind: str
    extra: tuple[str, ...]
    mode: str
    repo: Path
    profile: str
    dispatch_id: str
    remote: bool = False
    environ: Mapping[str, str] | None = None


def scope_launch_args(launch: ScopeLaunch) -> tuple[str, ...]:
    extra = launch.extra
    if launch.remote or launch.kind not in {"claude", "codex", "grok"}:
        return extra
    chosen = select_profile(launch.mode, launch.repo, launch.profile)
    if launch.kind == "grok":
        if chosen != "oversee":
            return extra
        return (*extra, *(flag for flag in _GROK_OVERSEE_FLAGS if flag not in extra))
    if chosen == "full":
        return extra
    env = os.environ if launch.environ is None else launch.environ
    if launch.kind == "claude":
        return _claude_args(extra, chosen, launch.dispatch_id, env)
    return _codex_args(extra, chosen, env)


def scoped_herdr(herdr: Runner, scope: ScopeLaunch) -> Runner:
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


def _has_flag(args: Sequence[str], name: str) -> bool:
    return any(arg == name or arg.startswith(f"{name}=") for arg in args)


def _has_plugin_override(args: Sequence[str]) -> bool:
    nxt = (*args[1:], "")
    return any(
        (arg == "-c" and follow.startswith("plugins."))
        or arg.startswith(("-cplugins.", "-c=plugins."))
        for arg, follow in zip(args, nxt, strict=False)
    )


def _claude_args(
    extra: tuple[str, ...], profile: str, dispatch_id: str, env: Mapping[str, str]
) -> tuple[str, ...]:
    if _has_flag(extra, "--settings"):
        return extra
    catalog = claude_catalog(env)
    if not catalog:
        return extra
    folder = state_dir(env) / "plugin-scope"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{dispatch_id}-claude.json"
    payload = {"enabledPlugins": claude_plugin_map(profile, catalog)}
    atomic_write(path, json.dumps(payload, indent=2, sort_keys=True) + "\n")
    return (*extra, "--settings", str(path))


def _codex_args(
    extra: tuple[str, ...], profile: str, env: Mapping[str, str]
) -> tuple[str, ...]:
    if _has_plugin_override(extra):
        return extra
    catalog = codex_catalog(env)
    if not catalog:
        return extra
    scoped = claude_plugin_map(profile, catalog)
    flags = [
        item
        for plugin_id, enabled in sorted(catalog.items())
        if enabled and not scoped[plugin_id]
        for item in ("-c", f"plugins.{plugin_id}.enabled=false")
    ]
    return (*extra, *flags)

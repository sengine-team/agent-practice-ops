"""CLI parser and entry point for ``agent-ops pipeline``."""

from __future__ import annotations

import json
import os
import sys
from typing import TYPE_CHECKING

from agent_ops import dispatch_worker, divisions, herdr_launch, pipeline

if TYPE_CHECKING:
    import argparse
    from collections.abc import Callable
    from typing import Protocol

    class _SubParsers(Protocol):
        def add_parser(
            self, name: str, *, help: str = ...
        ) -> argparse.ArgumentParser: ...


def register(sub: _SubParsers, kinds: tuple[str, ...]) -> None:
    """Register the ``pipeline`` subcommand on ``sub``."""
    configure_pipeline_parser(
        sub.add_parser("pipeline", help="drive build -> review -> land"), kinds
    )


def configure_pipeline_parser(
    cmd: argparse.ArgumentParser, kinds: tuple[str, ...]
) -> None:
    """Register ``agent-ops pipeline`` arguments on ``cmd``."""
    cmd.description = (
        "Deterministically drive build -> verify clean commit -> review -> "
        "fast-forward merge into the integration branch (published integration branches push to origin automatically)."
    )
    _ = cmd.add_argument(
        "repo", nargs="?", default="", help="target repository path or project name"
    )
    _ = cmd.add_argument(
        "task",
        nargs="?",
        default="",
        help="concise build task brief (omit with --dispatch)",
    )
    _ = cmd.add_argument(
        "--dispatch",
        default="",
        help="attach to an existing active build dispatch ID instead of spawning one",
    )
    dispatch_worker.add_build_flags(cmd)
    _ = cmd.add_argument("--kind", choices=kinds, default=None, help="build host kind")
    _ = cmd.add_argument("--model", default=None, help="build host native model ID")
    _ = cmd.add_argument(
        "--strength",
        choices=pipeline.STRENGTHS,
        help="build quota-select strength when --kind is omitted",
    )
    _ = cmd.add_argument(
        "--effort",
        choices=pipeline.EFFORTS,
        help="build quota-select effort when --kind is omitted",
    )
    _ = cmd.add_argument("--name", default="", help="optional build worker slug")
    _ = cmd.add_argument("--permissions", choices=herdr_launch.PERMISSION_LEVELS)
    _ = cmd.add_argument(
        "--review-kind", choices=kinds, default=None, help="reviewer host kind"
    )
    _ = cmd.add_argument(
        "--review-model", default=None, help="reviewer native model ID"
    )
    _ = cmd.add_argument(
        "--review-strength",
        choices=pipeline.STRENGTHS,
        help="quota-select hint; ignored once a reviewer kind is set",
    )
    _ = cmd.add_argument(
        "--review-effort",
        choices=pipeline.EFFORTS,
        help="reviewer quota-select effort when --review-kind is omitted",
    )
    _ = cmd.add_argument(
        "--review-task", default="", help="optional extra instructions for the reviewer"
    )
    _ = cmd.add_argument("--review-permissions", choices=herdr_launch.PERMISSION_LEVELS)
    _ = cmd.add_argument(
        "--base", default="", help="target integration branch (default: repo base)"
    )
    _ = cmd.add_argument(
        "--poll-interval",
        type=float,
        default=pipeline.DEFAULT_POLL_INTERVAL,
        help="seconds between brief polls (default 5)",
    )
    _ = cmd.add_argument(
        "--timeout",
        default=pipeline.DEFAULT_TIMEOUT,
        help="max wait per stage such as 30m or 2h (default 2h)",
    )
    publication = cmd.add_mutually_exclusive_group()
    _ = publication.add_argument(
        "--local-only",
        action="store_true",
        help="land without pushing anything; a later managed push of the target still includes it",
    )
    _ = publication.add_argument(
        "--push",
        action="store_true",
        help="require publication to --remote after a clean fast-forward merge (default automatic origin push for published targets)",
    )
    _ = cmd.add_argument(
        "--remote", default="origin", help="git remote for --push (default origin)"
    )
    _ = cmd.add_argument(
        "--json", dest="json_out", action="store_true", help="emit JSON output"
    )


def _str_opt(args: argparse.Namespace, name: str, default: str = "") -> str:
    raw: object = getattr(args, name, default)
    return raw.strip() if isinstance(raw, str) else default


def _opt_str(args: argparse.Namespace, name: str) -> str | None:
    raw: object = getattr(args, name, None)
    return raw if isinstance(raw, str) and raw else None


def options_from_args(
    args: argparse.Namespace,
    perm_fn: Callable[[str, int, str | None], herdr_launch.PermSpec],
) -> pipeline.PipelineOptions:
    """Build validated ``PipelineOptions`` from parsed CLI arguments."""
    repo, task, did = (
        _str_opt(args, "repo"),
        _str_opt(args, "task"),
        _str_opt(args, "dispatch"),
    )
    if did and (repo or task):
        raise ValueError("Pass either `<repo> <task>` or `--dispatch <id>`, not both.")
    if not did and not (repo and task):
        raise ValueError("Pass `<repo> <task>` or `--dispatch <id>`.")
    design, scope = _str_opt(args, "design"), _str_opt(args, "scope")
    if did and (design or scope):
        raise ValueError("--design and --scope apply when starting a new build.")
    raw_poll: object = getattr(args, "poll_interval", pipeline.DEFAULT_POLL_INTERVAL)
    poll = (
        float(raw_poll)
        if isinstance(raw_poll, (int, float))
        else pipeline.DEFAULT_POLL_INTERVAL
    )
    if poll <= 0:
        raise ValueError("--poll-interval must be positive.")
    timeout = pipeline.parse_duration_seconds(
        _str_opt(args, "timeout", pipeline.DEFAULT_TIMEOUT)
    )
    return pipeline.PipelineOptions(
        repo=repo,
        task=task,
        dispatch_id=did,
        kind=_str_opt(args, "kind"),
        model=_opt_str(args, "model"),
        strength=_str_opt(args, "strength"),
        effort=_str_opt(args, "effort"),
        name=_str_opt(args, "name"),
        permissions=perm_fn("build", 1, _opt_str(args, "permissions")),
        review_kind=_str_opt(args, "review_kind"),
        review_model=_opt_str(args, "review_model"),
        review_strength=_str_opt(args, "review_strength"),
        review_effort=_str_opt(args, "review_effort"),
        review_task=_str_opt(args, "review_task"),
        review_permissions=perm_fn("review", 1, _opt_str(args, "review_permissions")),
        base_branch=_str_opt(args, "base"),
        poll_interval=poll,
        timeout_seconds=timeout,
        push=bool(getattr(args, "push", False)),
        remote=_str_opt(args, "remote", "origin") or "origin",
        local_only=bool(getattr(args, "local_only", False)),
        design=design,
        scope=scope,
    )


def report(res: pipeline.PipelineResult, *, json_out: bool) -> int:
    if json_out:
        _ = sys.stdout.write(f"{json.dumps(res.to_dict())}\n")
        return 0 if res.ok else 1
    if res.ok:
        pushed = " (pushed)" if res.pushed else ""
        if res.local_only:
            pushed = " (not pushed: local-only)"
        _ = sys.stdout.write(
            f"pipeline: landed {res.commit[:12]} into {res.target_branch}{pushed} "
            f"[build: {res.build_dispatch_id}, review: {res.review_dispatch_id}]\n"
        )
        return 0
    _ = sys.stderr.write(f"agent-ops pipeline ({res.stage}): {res.detail}\n")
    return 1


def cmd_pipeline_args(
    args: argparse.Namespace,
    perm_fn: Callable[[str, int, str | None], herdr_launch.PermSpec],
) -> int:
    """CLI entry point for ``agent-ops pipeline``."""
    denied = divisions.require_orchestrator(os.environ)
    if denied is not None:
        _ = sys.stderr.write(f"agent-ops: {denied}\n")
        return 1
    try:
        opts = options_from_args(args, perm_fn)
    except ValueError as exc:
        _ = sys.stderr.write(f"agent-ops: {exc}\n")
        return 2
    json_out = bool(getattr(args, "json_out", False))
    stream = sys.stderr if json_out else sys.stdout
    deps = pipeline.PipelineDeps(on_stage=lambda msg: _write_stage(stream, msg))
    try:
        res = pipeline.run_pipeline(opts, deps)
    except ValueError as exc:
        _ = sys.stderr.write(f"agent-ops: {exc}\n")
        return 2
    return report(res, json_out=json_out)


def _write_stage(stream: object, message: str) -> None:
    write = getattr(stream, "write", None)
    if callable(write):
        _ = write(f"pipeline: {message}\n")

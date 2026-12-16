"""`agent-ops recipe` and the tick hook that runs one queued recipe."""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from shlex import join
from typing import TYPE_CHECKING, TypeGuard

from agent_ops.divisions import make_id, require_orchestrator
from agent_ops.recipe_exec.invoke import GitCheckout, SubprocessRun
from agent_ops.recipe_exec.records import (
    DEFAULT_TIMEOUT_S,
    Record,
    check_division,
    check_timeout,
)
from agent_ops.recipe_exec.report import LiveReporter
from agent_ops.recipe_exec.run import Services, execute_queued
from agent_ops.recipe_exec.store import append, load, log_file
from agent_ops.recipe_runner.core import Recipe

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence


class Denied(Exception):
    """A worker or other non-lead session tried to queue or run a recipe."""


def bind(parser: argparse.ArgumentParser) -> None:
    """Register `recipe queue`, `recipe list`, and `recipe run`."""
    sub = parser.add_subparsers(dest="recipe_command", required=True)
    queue = sub.add_parser("queue", help="queue one allowlisted command")
    queue.add_argument("--repo", required=True)
    queue.add_argument("--sha", required=True)
    queue.add_argument("--division", required=True)
    queue.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT_S)
    queue.add_argument("recipe_argv", nargs=argparse.REMAINDER)
    listed = sub.add_parser("list", help="list queued and finished recipes")
    listed.add_argument("--json", dest="json_out", action="store_true")
    run = sub.add_parser("run", help="run queued recipes")
    run.add_argument("--id", dest="recipe_id")


def cmd_args(
    args: argparse.Namespace,
    *,
    environ: Mapping[str, str] | None = None,
    now: float | None = None,
    services: Services | None = None,
) -> int:
    """Run one recipe command and return its exit code."""
    env = os.environ if environ is None else environ
    moment = time.time() if now is None else now
    bound = live_services() if services is None else services
    try:
        return _dispatch(args, env, moment, bound)
    except Denied as exc:
        sys.stderr.write(f"agent-ops: {exc}\n")
        return 1
    except ValueError as exc:
        sys.stderr.write(f"agent-ops: {exc}\n")
        return 2


def tick_lines(
    *, now: float | None = None, services: Services | None = None
) -> tuple[str, ...]:
    """Run at most one due recipe. A bad queue becomes one error line."""
    moment = time.time() if now is None else now
    bound = live_services() if services is None else services
    try:
        return execute_queued(bound, now=moment, limit=1, recipe_id=None, isolate=False)
    except (OSError, ValueError) as exc:
        return (f"recipes: {exc}",)


def go(
    then: Callable[[], int],
    write: Callable[[str], None],
    *,
    now: float | None = None,
    services: Services | None = None,
) -> int:
    """Run dispatch integration, then one queued recipe."""
    code = then()
    for line in tick_lines(now=now, services=services):
        write(line)
    return code


def live_services() -> Services:
    return Services(GitCheckout(), SubprocessRun(), LiveReporter())


def command_argv(words: Sequence[str]) -> tuple[str, ...]:
    """Drop one leading `--` separator and require a command."""
    parts = list(words)
    if parts[:1] == ["--"]:
        parts = parts[1:]
    if not parts:
        raise ValueError("recipe command is required")
    return tuple(parts)


def _dispatch(
    args: argparse.Namespace, env: Mapping[str, str], now: float, services: Services
) -> int:
    command = getattr(args, "recipe_command", None)
    if command == "list":
        return _list(args)
    if command == "queue":
        _deny(env)
        return _queue(args, now)
    if command == "run":
        _deny(env)
        return _run(args, now, services)
    raise ValueError("recipe command is required")


def _deny(env: Mapping[str, str]) -> None:
    denied = require_orchestrator(env)
    if denied is not None:
        raise Denied(denied)


def _queue(args: argparse.Namespace, now: float) -> int:
    recipe = Recipe(_text(args, "repo"), _text(args, "sha"), command_argv(_words(args)))
    division = check_division(_text(args, "division"))
    timeout_s = check_timeout(_number(args, "timeout"))
    recipe_id = make_id("r", now)
    record = Record(
        id=recipe_id,
        repo=recipe.repo,
        expected_sha=recipe.expected_sha,
        argv=recipe.argv,
        division=division,
        timeout_s=timeout_s,
        status="queued",
        created=now,
        started=None,
        log_path=str(log_file(recipe_id)),
        brief_id="",
        dispatch_id="",
    )
    append(record)
    _write(f"queued {record.id}")
    return 0


def _list(args: argparse.Namespace) -> int:
    rows = load()
    if getattr(args, "json_out", False) is True:
        _write(json.dumps([row.to_dict() for row in rows], indent=2))
        return 0
    if not rows:
        _write("No recipes.")
        return 0
    for row in rows:
        _write(f"{row.status} {row.id} {join(row.argv)}")
    return 0


def _run(args: argparse.Namespace, now: float, services: Services) -> int:
    recipe_id = _optional(args, "recipe_id")
    lines = execute_queued(
        services, now=now, limit=None, recipe_id=recipe_id, isolate=True
    )
    if lines:
        for line in lines:
            _write(line)
        return 0
    _write("No recipes." if recipe_id else "No queued recipes.")
    return 0


def _text(args: argparse.Namespace, name: str) -> str:
    value = getattr(args, name, None)
    if not isinstance(value, str):
        raise ValueError(f"{name} must be a string")
    return value


def _number(args: argparse.Namespace, name: str) -> float:
    value = getattr(args, name, None)
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ValueError(f"{name} must be a number of seconds")
    return float(value)


def _is_list(value: object) -> TypeGuard[list[object]]:
    return isinstance(value, list)


def _words(args: argparse.Namespace) -> tuple[str, ...]:
    value: object = getattr(args, "recipe_argv", None)
    if not _is_list(value):
        raise ValueError("recipe command is required")
    return tuple(_word(part) for part in value)


def _word(part: object) -> str:
    if not isinstance(part, str):
        raise ValueError("recipe command is required")
    return part


def _optional(args: argparse.Namespace, name: str) -> str | None:
    value = getattr(args, name, None)
    if not isinstance(value, str) or not value.strip():
        return None
    return value


def _write(line: str) -> None:
    sys.stdout.write(f"{line}\n")

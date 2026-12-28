"""Read-only workshop health checks configured in [workshop_health].

Set enabled = true in config.toml to opt in, or false for maintenance.
The default unit list honors the desk-sleep opt-out marker.
Set required_units to override the default main-host unit list.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import TYPE_CHECKING, cast

from agent_ops import division_pause, divisions, paths

if TYPE_CHECKING:
    from collections.abc import Callable

WATCHDOG = "agent-ops-workshop-health.timer"
DESK_SLEEP = "agent-ops-desk-sleep.timer"
DEFAULT_UNITS = (
    "agent-ops-tick.timer",
    "agent-ops-reap-panes.timer",
    DESK_SLEEP,
    "agent-ops-light-clean.timer",
    "agent-ops-deep-clean.timer",
    "agent-ops-dashboard.service",
)


def _configured_units() -> tuple[str, ...]:
    try:
        raw: dict[str, object] = tomllib.loads(
            paths.config_file().read_text(encoding="utf-8")
        )
    except FileNotFoundError:
        return ()
    table = raw.get("workshop_health", {})
    if not isinstance(table, dict):
        raise ValueError("workshop_health must be a table")
    settings = cast("dict[str, object]", table)
    enabled = settings.get("enabled", False)
    if not isinstance(enabled, bool):
        raise ValueError("workshop_health.enabled must be a boolean")
    if not enabled:
        return ()
    if "required_units" not in settings:
        config_home = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
        marker = config_home / "systemd/user/.agent-ops-desk-sleep-disabled"
        if marker.exists():
            return tuple(unit for unit in DEFAULT_UNITS if unit != DESK_SLEEP)
        return DEFAULT_UNITS
    return _validate_required_units(settings["required_units"])


def _validate_required_units(units: object) -> tuple[str, ...]:
    if not isinstance(units, list) or not units:
        raise ValueError("workshop_health.required_units must be a nonempty list")
    validated: list[str] = []
    for unit in cast("list[object]", units):
        if not isinstance(unit, str) or not re.fullmatch(
            r"[A-Za-z0-9_.:@-]+\.(timer|service)", unit
        ):
            raise ValueError(
                "workshop_health.required_units must name timers or services"
            )
        if unit == WATCHDOG:
            raise ValueError("the watchdog timer is checked separately")
        validated.append(unit)
    return tuple(dict.fromkeys(validated))


def _problem(state: dict[str, str], *, timer: bool, paired: bool) -> str:
    load = state.get("LoadState")
    if load == "masked" or state.get("UnitFileState") in {"masked", "masked-runtime"}:
        return "masked"
    if load != "loaded":
        return "missing" if load in {None, "not-found"} else f"load state {load}"
    active = state.get("ActiveState", "unknown")
    if active == "failed":
        return "failed"
    if paired:
        return ""
    sub = state.get("SubState", "unknown")
    if active != "active" or (timer and sub not in {"waiting", "running"}):
        return f"{active} ({sub})"
    return ""


def _unit_problems(units: tuple[str, ...], *, include_watchdog: bool) -> list[str]:
    paired = dict.fromkeys(
        unit.removesuffix(".timer") + ".service"
        for unit in units
        if unit.endswith(".timer")
    )
    required = (*units, WATCHDOG) if include_watchdog else units
    requested = tuple(dict.fromkeys((*required, *paired)))
    result = subprocess.run(
        [
            "systemctl",
            "--user",
            "show",
            "--all",
            "--property=Id,Names,LoadState,UnitFileState,ActiveState,SubState",
            "--",
            *requested,
        ],
        capture_output=True,
        text=True,
        errors="replace",
        timeout=5,
        check=False,
    )
    states: dict[str, dict[str, str]] = {}
    for block in result.stdout.strip().split("\n\n"):
        state = dict(line.split("=", 1) for line in block.splitlines() if "=" in line)
        for name in {state.get("Id", ""), *state.get("Names", "").split()}:
            if name:
                states[name] = state
    if result.returncode and not states:
        return [
            f"user systemd manager unavailable: {result.stderr.strip() or result.returncode}"
        ]
    problems: list[str] = []
    for name in requested:
        problem = _problem(
            states.get(name, {}),
            timer=name.endswith(".timer"),
            paired=name not in required,
        )
        if problem:
            problems.append(f"{name}: {problem}")
    return problems


def check(*, include_watchdog: bool = False) -> list[str]:
    """Report degraded workshop units when configured divisions can work."""
    try:
        units = _configured_units()
    except (OSError, ValueError) as exc:
        return [f"configuration error: {exc}"]
    if not units or not (divisions.load_divisions().keys() - division_pause.paused()):
        return []
    try:
        return _unit_problems(units, include_watchdog=include_watchdog)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return [f"user systemd manager unavailable: {exc}"]


def report(out: Callable[[str], None], *, include_watchdog: bool = False) -> int:
    """Emit diagnostics and return a failing status when degraded."""
    problems = check(include_watchdog=include_watchdog)
    for problem in problems:
        out(f"Workshop health: {problem}")
    return int(bool(problems))


def stderr(message: str) -> None:
    """Write diagnostics without mixing them into command output."""
    _ = sys.stderr.write(f"{message}\n")

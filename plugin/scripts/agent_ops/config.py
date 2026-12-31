"""The owner's settings: which rules pause a run and which only log.

The file is ``$XDG_CONFIG_HOME/agent-ops/config.toml``::

    mode = "observe"            # every rule's default
    [rules]
    no-progress = "enforce"     # one rule's own mode
    [undeclared]
    idle_minutes = 120
    max_agents = 400
    [desks]
    sleep_after_minutes = 20    # idle time before a division desk may sleep
    owner_chat_idle_minutes = 60  # idle time before a non-oversee owner chat closes
    [guards]
    owner_question = "enforce"  # or "observe" / "off"; also ready_ack
    owner_question_codex = "observe"  # Codex; observe by default
    owner_question_grok = "observe"  # Grok workers only; observe by default
    # [retirement.pins.<dispatch-id>] and [retirement.authorizations] activate
    # ``dispatch-retire``; see ``retirement_config``. Empty by default.

Every rule ships in observe mode, so each signal starts as a warning. Rereads
are always observed, whatever the file says. A missing file gives the
defaults; a broken file or value is skipped and logged as ``config-error``.
"""

from __future__ import annotations

import shlex
import tomllib
from dataclasses import dataclass, field
from functools import lru_cache
from typing import TYPE_CHECKING, Literal, cast

from agent_ops import paths
from agent_ops.permissions import (
    HIGH_IRREVERSIBILITY,
    PERMISSION_LEVELS,
    PERMISSION_ROLES,
    PermissionLevel,
    PermissionPolicy,
    matched_deny_command,
    parse_permissions,
    systemd_run_deny_reason,
)
from agent_ops.runs import log_event
from agent_ops.tiers import Tier, TierTarget, parse_tier

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

__all__ = [
    "ALWAYS_OBSERVED",
    "HIGH_IRREVERSIBILITY",
    "MODES",
    "PERMISSION_LEVELS",
    "PERMISSION_ROLES",
    "RULES",
    "Config",
    "Mode",
    "PermissionLevel",
    "PermissionPolicy",
    "Rule",
    "load_config",
    "matched_deny_command",
    "shell_deny_reason",
]


Mode = Literal["observe", "enforce"]
Rule = Literal[
    "no-progress",
    "gate-repeat",
    "defect-repeat",
    "repeat-call",
    "ping-pong",
    "no-tool-turns",
    "agents-per-item",
    "deadline",
    "max-agents",
    "gate-rate",
    "undeclared-idle",
    "undeclared-agents",
    "reread",
    "build-scope",
    "plan-unit",
    "pre-install",
    "post-install",
]
RULES: tuple[Rule, ...] = (
    "no-progress",
    "gate-repeat",
    "defect-repeat",
    "repeat-call",
    "ping-pong",
    "no-tool-turns",
    "agents-per-item",
    "deadline",
    "max-agents",
    "gate-rate",
    "undeclared-idle",
    "undeclared-agents",
    "reread",
    "build-scope",
    "plan-unit",
    "pre-install",
    "post-install",
)
MODES: tuple[Mode, ...] = ("observe", "enforce")
ALWAYS_OBSERVED: frozenset[Rule] = frozenset({"reread", "build-scope"})


def _no_modes() -> dict[Rule, Mode]:
    return {}


def _no_tiers() -> dict[Tier, tuple[TierTarget, ...]]:
    return {}


@dataclass(frozen=True)
class Config:
    """Rule modes and the limits that are not part of a run's declaration."""

    default_mode: Mode = "observe"
    modes: Mapping[Rule, Mode] = field(default_factory=_no_modes)
    tiers: Mapping[Tier, tuple[TierTarget, ...]] = field(default_factory=_no_tiers)
    permissions: PermissionPolicy = field(default_factory=PermissionPolicy)
    undeclared_idle_minutes: int = 120
    undeclared_max_agents: int = 400
    reread_min_lines: int = 1500
    reread_count: int = 4
    desk_sleep_minutes: int = 20
    owner_chat_idle_minutes: int = 60
    oversee_inbox_pointer: bool = True
    guards: Mapping[str, object] = field(default_factory=dict[str, object])

    def mode(self, rule: Rule) -> Mode:
        if rule in ALWAYS_OBSERVED:
            return "observe"
        return self.modes.get(rule, self.default_mode)


_MODE_BY_NAME: Mapping[object, Mode] = {mode: mode for mode in MODES}
_RULE_BY_NAME: Mapping[str, Rule] = {rule: rule for rule in RULES}


def _as_mode(value: object) -> Mode | None:
    return _MODE_BY_NAME.get(value) if isinstance(value, str) else None


def _table(raw: Mapping[str, object], key: str) -> Mapping[str, object]:
    value = raw.get(key, {})
    if not isinstance(value, dict):
        log_event("config-error", key=key, error="not a table")
        return {}
    items = cast("dict[object, object]", value)
    return {str(k): v for k, v in items.items()}


def _positive(table: Mapping[str, object], key: str, default: int) -> int:
    value = table.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        log_event("config-error", key=key, error=f"not a positive number: {value!r}")
        return default
    return value


def _parse_tier_entry(spec: str) -> TierTarget | None:
    kind_raw, sep, rest = spec.partition(":")
    kind = kind_raw.strip().lower()
    if not kind:
        return None
    if not sep or not rest.strip():
        return TierTarget(kind=kind)
    try:
        args = tuple(shlex.split(rest))
    except ValueError:
        return None
    return TierTarget(kind=kind, cli_args=args)


def _parse_tiers(raw: Mapping[str, object]) -> dict[Tier, tuple[TierTarget, ...]]:
    parsed: dict[Tier, tuple[TierTarget, ...]] = {}
    for name, value in _table(raw, "tiers").items():
        try:
            tier = parse_tier(name)
        except ValueError:
            log_event(
                "config-error", key=f"tiers.{name}", error=f"unknown tier {name!r}"
            )
            continue
        if not isinstance(value, list):
            log_event("config-error", key=f"tiers.{name}", error="not a list")
            continue
        targets: list[TierTarget] = []
        for item in cast("list[object]", value):
            target = _parse_tier_entry(item) if isinstance(item, str) else None
            if target is None:
                log_event(
                    "config-error", key=f"tiers.{name}", error=f"bad target {item!r}"
                )
                continue
            targets.append(target)
        if targets:
            parsed[tier] = tuple(targets)
    return parsed


def _parse_config(raw: Mapping[str, object]) -> Config:
    default_mode: Mode = "observe"
    if "mode" in raw:
        chosen = _as_mode(raw["mode"])
        if chosen is None:
            log_event("config-error", key="mode", error=f"unknown mode {raw['mode']!r}")
        else:
            default_mode = chosen
    modes: dict[Rule, Mode] = {}
    for name, value in _table(raw, "rules").items():
        rule = _RULE_BY_NAME.get(name)
        mode = _as_mode(value)
        if rule is None or mode is None:
            log_event(
                "config-error", key=f"rules.{name}", error=f"bad rule or mode {value!r}"
            )
            continue
        modes[rule] = mode
    undeclared = _table(raw, "undeclared")
    desks = _table(raw, "desks")
    return Config(
        default_mode=default_mode,
        modes=modes,
        tiers=_parse_tiers(raw),
        permissions=parse_permissions(_table(raw, "permissions")),
        undeclared_idle_minutes=_positive(undeclared, "idle_minutes", 120),
        undeclared_max_agents=_positive(undeclared, "max_agents", 400),
        desk_sleep_minutes=_positive(desks, "sleep_after_minutes", 20),
        owner_chat_idle_minutes=_positive(desks, "owner_chat_idle_minutes", 60),
        oversee_inbox_pointer=_table(raw, "oversee").get("inbox_pointer") is not False,
        guards=_table(raw, "guards"),
    )


@lru_cache(maxsize=32)
def _read_config(source: Path, _stamp: tuple[int, int, int, int]) -> Config:
    raw: dict[str, object] = tomllib.loads(source.read_text())
    return _parse_config(raw)


def load_config(path: Path | None = None) -> Config:
    """Read the config file, falling back to the defaults."""
    source = path or paths.config_file()
    try:
        info = source.stat()
        stamp = (info.st_mtime_ns, info.st_ctime_ns, info.st_size, info.st_ino)
        return _read_config(source, stamp)
    except FileNotFoundError:
        return Config()
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        log_event("config-error", path=str(source), error=str(exc))
        return Config()


def shell_deny_reason(
    host: str,
    environ: Mapping[str, str],
    command: str,
    segments: Sequence[Sequence[str]] | None,
    *,
    default_denied: bool = False,
) -> str:
    """Enforce custom ``deny_commands`` and Grok default deny rules at PreToolUse."""
    dispatched = bool(environ.get("AGENT_OPS_DISPATCH_ID"))
    mode = (environ.get("AGENT_OPS_MODE") or environ.get("AGENT_RUNS_MODE", "")).strip()
    managed = dispatched or mode == "route" or bool(environ.get("AGENT_RUNS_RUN_ID"))
    if host == "grok" or managed:
        matched = matched_deny_command(
            command, load_config().permissions.deny_commands, segments
        )
        if matched:
            return f"Command `{matched}` is denied by `[permissions] deny_commands`."
    if host == "grok" and not (dispatched and mode == "release") and default_denied:
        return (
            "Automated agent sessions may not run sudo, pkexec, force-push, "
            "release, tag-writing or publish commands."
        )
    return systemd_run_deny_reason(command, segments)

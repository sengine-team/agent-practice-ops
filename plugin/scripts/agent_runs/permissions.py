"""Host tool-permission policy parsed from ``[permissions]`` in config.toml."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal

from agent_runs.runs import log_event

if TYPE_CHECKING:
    from collections.abc import Mapping

PermissionLevel = Literal["prompt", "accept-edits", "auto", "bypass"]
PERMISSION_LEVELS: tuple[PermissionLevel, ...] = (
    "prompt",
    "accept-edits",
    "auto",
    "bypass",
)
PERMISSION_ROLES: frozenset[str] = frozenset(
    {"oversee", "route", "plan", "consult", "research", "intake", "build", "review"}
)
_PERM_RANK: Mapping[PermissionLevel, int] = {
    "prompt": 0,
    "accept-edits": 1,
    "auto": 2,
    "bypass": 3,
}
HIGH_IRREVERSIBILITY = 3


def _no_role_perms() -> dict[str, PermissionLevel]:
    return {}


@dataclass(frozen=True)
class PermissionPolicy:
    """Host tool-permission policy by role and unit irreversibility."""

    default: PermissionLevel = "bypass"
    roles: Mapping[str, PermissionLevel] = field(default_factory=_no_role_perms)
    high_irreversibility: PermissionLevel = "auto"

    def for_role(self, role: str, irreversibility: int = 1) -> PermissionLevel:
        """Resolve effective permission level for ``role`` and ``irreversibility``."""
        chosen = self.roles.get(role, self.default)
        if (
            irreversibility >= HIGH_IRREVERSIBILITY
            and _PERM_RANK[chosen] > _PERM_RANK[self.high_irreversibility]
        ):
            return self.high_irreversibility
        return chosen


def _as_permission(value: object) -> PermissionLevel | None:
    for level in PERMISSION_LEVELS:
        if value == level:
            return level
    return None


def parse_permissions(table: Mapping[str, object]) -> PermissionPolicy:
    """Parse ``[permissions]`` from config.toml, logging bad entries."""
    if not table:
        return PermissionPolicy()
    default_level: PermissionLevel = "bypass"
    high_level: PermissionLevel = "auto"
    roles: dict[str, PermissionLevel] = {}
    for key, val in table.items():
        level = _as_permission(val)
        if level is None:
            log_event(
                "config-error",
                key=f"permissions.{key}",
                error=f"bad permission level {val!r}",
            )
            continue
        if key == "default":
            default_level = level
        elif key == "high_irreversibility":
            high_level = level
        elif key in PERMISSION_ROLES:
            roles[key] = level
        else:
            log_event(
                "config-error",
                key=f"permissions.{key}",
                error=f"unknown permission role {key!r}",
            )
    return PermissionPolicy(
        default=default_level, roles=roles, high_irreversibility=high_level
    )

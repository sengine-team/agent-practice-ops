"""Before a Codex session starts: re-trust what is safe, then report every hook still untrusted.

A Codex session whose hooks are not all trusted stops at "Hooks need review" and waits for the
owner. ``check_launch_hooks`` asks ``codex app-server`` for the hooks of the session's folder
(about 0.2 s), re-trusts the untrusted hooks of owner-local plugins under the same rule as
``agent-ops trust-codex-hooks``, and lists what is left. User and project hooks are never
re-trusted here.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_ops.codex_app_server import AppServerError, CodexAppServer, app_server_home
from agent_ops.codex_hook_trust import TRUSTED, listed_hooks, trust_shipped_hooks
from agent_ops.codex_local_plugins import local_plugin

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from contextlib import AbstractContextManager
    from pathlib import Path

    from agent_ops.codex_hook_trust import AppServer
    from agent_ops.jsontypes import JsonObject

    Connect = Callable[[], AbstractContextManager[AppServer]]


@dataclass(frozen=True)
class HookCheck:
    """Hooks still untrusted after one launch check, and what the check did."""

    untrusted: tuple[str, ...] = ()
    retrusted: tuple[str, ...] = ()
    refused: tuple[str, ...] = ()
    error: str = ""
    untrusted_sources: frozenset[str] = frozenset()

    @property
    def ok(self) -> bool:
        """True when Codex can start without a hook-review dialog."""
        return not self.untrusted and not self.error


def _untrusted(hooks: Sequence[JsonObject]) -> list[JsonObject]:
    return [
        h
        for h in hooks
        if h.get("trustStatus") not in TRUSTED and h.get("enabled") is not False
    ]


def _plugins(hooks: Sequence[JsonObject]) -> list[str]:
    ids = {h.get("pluginId") for h in hooks if h.get("source") == "plugin"}
    return sorted(i for i in ids if isinstance(i, str) and i)


def _check(server: AppServer, cwd: Path, home: Path | None) -> HookCheck:
    pending = _untrusted(listed_hooks(server, cwd))
    if not pending:
        return HookCheck()
    home = home or app_server_home(server)
    retrusted: list[str] = []
    refused: list[str] = []
    for plugin_id in _plugins(pending):
        try:
            report = trust_shipped_hooks(server, local_plugin(plugin_id, home), cwd=cwd)
        except (OSError, ValueError) as exc:
            refused.append(f"{plugin_id}: {exc}")
            continue
        retrusted.extend(report.trusted)
        refused.extend(report.problems)
    remaining = _untrusted(listed_hooks(server, cwd))
    left = tuple(sorted(str(h.get("key")) for h in remaining))
    sources = frozenset(
        source for h in remaining if isinstance(source := h.get("source"), str)
    )
    return HookCheck(left, tuple(retrusted), tuple(refused), untrusted_sources=sources)


def check_launch_hooks(
    cwd: Path, connect: Connect = CodexAppServer, home: Path | None = None
) -> HookCheck:
    """Re-trust safe hooks for a Codex session in ``cwd`` and report what stays untrusted.

    A failure to reach ``codex app-server`` is reported in ``error``, so the caller does not
    start a Codex session it could not check. A plugin whose files cannot be read is refused
    on its own; the other plugins are still re-trusted.
    """
    try:
        with connect() as server:
            return _check(server, cwd, home)
    except (AppServerError, OSError, ValueError) as exc:
        return HookCheck(error=f"could not list Codex hooks: {exc}")

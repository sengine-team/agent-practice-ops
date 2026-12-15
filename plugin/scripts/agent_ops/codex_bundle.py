"""Build and activate a self-contained, content-addressed local Codex hook bundle."""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING

from agent_ops.codex_app_server import CodexAppServer, app_server_home
from agent_ops.codex_bundle_files import build, publish
from agent_ops.codex_hook_files import trust_launch_files
from agent_ops.codex_hook_trust import (
    PLUGIN_ID,
    listed_hooks,
    plan_trust,
    trust_edit,
)
from agent_ops.codex_local_plugins import (
    local_plugin,
)
from agent_ops.codex_plugin_tree import managed_agent_ops, shipped_hooks
from agent_ops.jsontypes import JsonObject, is_list, loads_object

if TYPE_CHECKING:
    from agent_ops.codex_plugin_tree import ShippedPlugin


_SKILLS = re.compile(r"agent-ops@agent-practice-ops-local-skills-[a-f0-9]{64}")


def _managed(plugin_id: str) -> bool:
    return managed_agent_ops(plugin_id) or _SKILLS.fullmatch(plugin_id) is not None


def _plugins(server: CodexAppServer) -> JsonObject:
    config = server.request("config/read", JsonObject()).get("config")
    plugins = config.get("plugins") if isinstance(config, JsonObject) else None
    return plugins if isinstance(plugins, JsonObject) else JsonObject()


def active_plugins(server: CodexAppServer) -> list[str]:
    """List enabled Agent Ops selectors in Codex user configuration."""
    return [
        name
        for name, settings in _plugins(server).items()
        if _managed(name)
        and isinstance(settings, JsonObject)
        and settings.get("enabled") is not False
    ]


def _select(plugin: ShippedPlugin, skills: ShippedPlugin) -> None:
    # Overrides let Codex inspect the new bundle before enabling it in user config.
    selector = f"plugins.{plugin.plugin_id}.enabled"
    with CodexAppServer(overrides=(f"{selector}=true",)) as server:
        selected = {plugin.plugin_id, skills.plugin_id}
        current = set(active_plugins(server))
        report = plan_trust(listed_hooks(server, plugin.root), plugin, strict=True)
        if report.problems or set(report.hashes) != shipped_hooks(plugin).keys():
            raise ValueError("; ".join(report.problems) or "No enabled Agent Ops hooks")
        edit = trust_edit(report.pending)["edits"]
        edits = edit if is_list(edit) and report.pending else []
        for name in sorted(current - selected):
            edits.append(
                JsonObject(
                    keyPath=f"plugins.{name}.enabled",
                    mergeStrategy="replace",
                    value=False,
                )
            )
        for name in sorted(selected):
            edits.append(
                JsonObject(
                    keyPath=f"plugins.{name}.enabled",
                    mergeStrategy="replace",
                    value=True,
                )
            )
        _ = server.request(
            "config/batchWrite", JsonObject(edits=edits, reloadUserConfig=False)
        )


def _selected_and_trusted(plugin: ShippedPlugin, skills: ShippedPlugin) -> bool:
    """Return whether the selected bundle has the complete, verified trust set."""
    with CodexAppServer() as server:
        active = set(active_plugins(server))
        if plugin.plugin_id not in active:
            return False
        report = plan_trust(listed_hooks(server, plugin.root), plugin, strict=True)
    if report.problems:
        raise ValueError("; ".join(report.problems))
    if report.pending or set(report.hashes) != shipped_hooks(plugin).keys():
        raise ValueError(
            "Selected Codex hooks need review. Check agent-ops trust-codex-hooks --dry-run."
        )
    return active == {plugin.plugin_id, skills.plugin_id}


def _marketplace(*args: str) -> str:
    try:
        return subprocess.run(
            ["codex", "plugin", "marketplace", *args],
            check=True,
            capture_output=True,
            text=True,
            timeout=30,
        ).stdout
    except subprocess.CalledProcessError as exc:
        raise ValueError(
            exc.stderr.strip() or f"Codex marketplace {args[0]} failed"
        ) from exc
    except subprocess.TimeoutExpired as exc:
        raise ValueError(f"Codex marketplace {args[0]} timed out") from exc


def _register(market: str, marketplace: Path) -> None:
    listing = loads_object(_marketplace("list", "--json"))
    markets = listing.get("marketplaces") if listing is not None else None
    if not is_list(markets):
        raise ValueError("Invalid response from Codex marketplace list")
    if not any(
        isinstance(item, JsonObject) and item.get("name") == market for item in markets
    ):
        _ = _marketplace("add", str(marketplace))


def _prepare(
    source: Path, providers: Path, home: Path, *, skills: bool = False
) -> ShippedPlugin:
    with TemporaryDirectory(prefix=".codex-stage-", dir=providers) as temp:
        stage = Path(temp)
        market, version = build(source, stage, skills=skills)
        marketplace = providers / "codex" / market
        publish(stage, marketplace)
    name = PLUGIN_ID.partition("@")[0]
    plugin_id = f"{name}@{market}"
    bundle = marketplace / "plugin"
    cache = home / "plugins/cache" / market / name / version
    publish(bundle, cache)
    _register(market, marketplace)
    plugin = local_plugin(plugin_id, home)
    if plugin.root != bundle:
        raise ValueError(f"Codex marketplace {market} points outside {marketplace}")
    return plugin


def install(source: Path, providers: Path, repo: Path) -> None:
    """Publish hook and skill bundles, then activate source-verified approvals."""
    if configured := os.environ.get("CODEX_HOME"):
        home = Path(configured).resolve()
    else:
        with CodexAppServer() as server:
            home = app_server_home(server)
    os.environ["CODEX_HOME"] = str(home)
    plugin = _prepare(source, providers, home)
    skills = _prepare(source, providers, home, skills=True)
    if _selected_and_trusted(plugin, skills):
        print(f"Codex hook bundle {plugin.plugin_id} is already installed and trusted.")
    else:
        _select(plugin, skills)
        if not _selected_and_trusted(plugin, skills):
            raise ValueError(f"Codex hook bundle {plugin.plugin_id} did not activate")
        print(f"Activated Codex hook bundle {plugin.plugin_id}.")
    with CodexAppServer() as server:
        report = trust_launch_files(server, repo, home, listed_hooks(server, repo))
    for key in report.trusted:
        print(f"Trusted Codex hook {key}.")
    for problem in report.problems:
        print(f"Codex hook review remains needed: {problem}")

"""Build and activate a self-contained, content-addressed local Codex hook bundle."""

from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING

from agent_ops.codex_app_server import CodexAppServer
from agent_ops.codex_bundle_files import build, publish
from agent_ops.codex_hook_trust import (
    PLUGIN_ID,
    listed_hooks,
    plan_trust,
    trust_edit,
)
from agent_ops.codex_local_plugins import (
    codex_home,
    local_plugin,
)
from agent_ops.codex_plugin_tree import managed_agent_ops, shipped_hooks
from agent_ops.commands import make_runner
from agent_ops.jsontypes import JsonObject, is_list, loads_object

if TYPE_CHECKING:
    from agent_ops.codex_plugin_tree import ShippedPlugin


def _plugins(server: CodexAppServer) -> JsonObject:
    config = server.request("config/read", JsonObject()).get("config")
    plugins = config.get("plugins") if isinstance(config, JsonObject) else None
    return plugins if isinstance(plugins, JsonObject) else JsonObject()


def active_plugins(server: CodexAppServer) -> list[str]:
    """List enabled Agent Ops selectors in Codex user configuration."""
    return [
        name
        for name, settings in _plugins(server).items()
        if managed_agent_ops(name)
        and isinstance(settings, JsonObject)
        and settings.get("enabled") is not False
    ]


def _select(plugin: ShippedPlugin) -> None:
    # Overrides let Codex inspect the new bundle before enabling it in user config.
    selector = f"plugins.{plugin.plugin_id}.enabled"
    with CodexAppServer(overrides=(f"{selector}=true",)) as server:
        current = [name for name in active_plugins(server) if name != plugin.plugin_id]
        report = plan_trust(listed_hooks(server, plugin.root), plugin, strict=True)
        if report.problems or set(report.hashes) != shipped_hooks(plugin).keys():
            raise ValueError("; ".join(report.problems) or "No enabled Agent Ops hooks")
        edit = trust_edit(report.pending)["edits"]
        edits = edit if is_list(edit) and report.pending else []
        for name in current:
            edits.append(
                JsonObject(
                    keyPath=f"plugins.{name}.enabled",
                    mergeStrategy="replace",
                    value=False,
                )
            )
        edits.append(JsonObject(keyPath=selector, mergeStrategy="replace", value=True))
        _ = server.request(
            "config/batchWrite", JsonObject(edits=edits, reloadUserConfig=False)
        )


def _selected_and_trusted(plugin: ShippedPlugin) -> bool:
    """Return whether the selected bundle has the complete, verified trust set."""
    with CodexAppServer() as server:
        if active_plugins(server) != [plugin.plugin_id]:
            return False
        report = plan_trust(listed_hooks(server, plugin.root), plugin, strict=True)
    if report.problems:
        raise ValueError("; ".join(report.problems))
    if report.pending or set(report.hashes) != shipped_hooks(plugin).keys():
        raise ValueError(
            "Selected Codex hooks need review. Check agent-ops trust-codex-hooks --dry-run."
        )
    return True


def install(source: Path, providers: Path) -> None:
    """Publish versioned source and cache roots, then activate source-verified approvals."""
    with TemporaryDirectory(prefix=".codex-stage-", dir=providers) as temp:
        stage = Path(temp)
        market, version = build(source, stage)
        marketplace = providers / "codex" / market
        publish(stage, marketplace)
    name = PLUGIN_ID.partition("@")[0]
    plugin_id = f"{name}@{market}"
    home = codex_home().resolve()
    bundle = marketplace / "plugin"
    cache = home / "plugins/cache" / market / name / version
    publish(bundle, cache)
    run = make_runner("codex")
    result = run(["plugin", "marketplace", "list", "--json"])
    if result.returncode:
        raise ValueError(result.stderr.strip() or "Cannot list Codex marketplaces")
    listing = loads_object(result.stdout)
    markets = listing.get("marketplaces") if listing is not None else None
    if not is_list(markets):
        raise ValueError("Invalid response from Codex marketplace list")
    if not any(
        isinstance(item, JsonObject) and item.get("name") == market for item in markets
    ):
        result = run(["plugin", "marketplace", "add", str(marketplace)])
        if result.returncode:
            raise ValueError(
                result.stderr.strip() or "Cannot register Codex marketplace"
            )
    plugin = local_plugin(plugin_id, home)
    if plugin.root != bundle:
        raise ValueError(f"Codex marketplace {market} points outside {marketplace}")
    if _selected_and_trusted(plugin):
        print(f"Codex hook bundle {version} is already installed and trusted.")
    else:
        _select(plugin)
        if not _selected_and_trusted(plugin):
            raise ValueError(f"Codex hook bundle {version} did not activate")
        print(f"Activated Codex hook bundle {version}.")

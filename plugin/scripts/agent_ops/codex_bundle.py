"""Build and activate a self-contained, content-addressed local Codex hook bundle."""

from __future__ import annotations

import ast
import hashlib
import json
import shutil
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING

from agent_ops.codex_app_server import CodexAppServer
from agent_ops.codex_hook_trust import (
    HOOKS_FILE,
    PLUGIN_ID,
    listed_hooks,
    plan_trust,
    trust_edit,
)
from agent_ops.codex_local_plugins import (
    MARKETPLACE_FILE,
    PLUGIN_FILE,
    codex_home,
    local_plugin,
    managed_agent_ops,
)
from agent_ops.codex_plugin_tree import SYMLINK, ShippedPlugin, tree_digest
from agent_ops.commands import make_runner
from agent_ops.jsontypes import JsonObject, is_list, loads_object

if TYPE_CHECKING:
    from collections.abc import Iterator

_MARKET = "agent-practice-ops-local"
_PACKAGE = "scripts/agent_ops"


def _imports(path: Path) -> Iterator[str]:
    for node in ast.walk(ast.parse(path.read_bytes(), filename=str(path))):
        if isinstance(node, ast.ImportFrom) and node.module == "agent_ops":
            yield from (name.name for name in node.names)
        elif isinstance(node, ast.ImportFrom) and (node.module or "").startswith(
            "agent_ops."
        ):
            yield (node.module or "").split(".")[1]


def _runtime(root: Path) -> set[str]:
    pending = ["hook", "__init__"]
    files = {HOOKS_FILE, "hooks/common/hook.py"}
    while pending:
        path = f"{_PACKAGE}/{pending.pop()}.py"
        if path not in files:
            files.add(path)
            pending.extend(_imports(root / path))
    return files


def _write(path: Path, data: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    _ = path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def _build(source: Path, stage: Path) -> tuple[str, str]:
    root = source / "plugin"
    bundle = stage / "plugin"
    for rel in sorted(_runtime(root)):
        dest = bundle / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        _ = shutil.copy2(root / rel, dest)
    manifest = loads_object((root / PLUGIN_FILE).read_text(encoding="utf-8"))
    if manifest is None or not isinstance(manifest.get("version"), str):
        raise ValueError("Missing version in the Codex plugin manifest")
    _ = manifest.pop("skills", None)
    fingerprint = json.dumps([manifest, tree_digest(bundle)], sort_keys=True).encode()
    digest = hashlib.sha256(fingerprint).hexdigest()
    market = f"{_MARKET}-{digest}"
    version = f"{manifest['version']}+local.{digest}"
    manifest["version"] = version
    _write(bundle / PLUGIN_FILE, manifest)

    listing = loads_object((source / MARKETPLACE_FILE).read_text(encoding="utf-8"))
    if listing is None:
        raise ValueError("Invalid Codex marketplace manifest")
    listing["name"] = market
    _write(stage / MARKETPLACE_FILE, listing)
    return market, version


def _publish(source: Path, target: Path) -> None:
    expected = tree_digest(source)
    if target.is_symlink() or SYMLINK in expected.values():
        raise ValueError(f"Unexpected symbolic link in Codex bundle at {target}")
    if target.exists():
        if tree_digest(target) != expected:
            raise ValueError(
                f"Codex bundle at {target} differs from the committed runtime"
            )
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".stage-", dir=target.parent) as temp:
        staged = Path(temp) / "tree"
        _ = shutil.copytree(source, staged)
        _ = staged.rename(target)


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
        if report.problems or not report.hashes:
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


def verify(plugin: ShippedPlugin) -> bool:
    """Return whether the selected bundle has the complete, verified trust set."""
    with CodexAppServer() as server:
        if active_plugins(server) != [plugin.plugin_id]:
            return False
        report = plan_trust(listed_hooks(server, plugin.root), plugin, strict=True)
    if report.problems:
        raise ValueError("; ".join(report.problems))
    return bool(report.hashes) and not report.pending


def install(source: Path, providers: Path) -> None:
    """Publish versioned source and cache roots, then activate source-verified approvals."""
    with TemporaryDirectory(prefix=".codex-stage-", dir=providers) as temp:
        stage = Path(temp)
        market, version = _build(source, stage)
        marketplace = providers / "codex" / market
        _publish(stage, marketplace)
    name = PLUGIN_ID.partition("@")[0]
    plugin_id = f"{name}@{market}"
    home = codex_home().resolve()
    bundle = marketplace / "plugin"
    cache = home / "plugins/cache" / market / name / version
    _publish(bundle, cache)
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
    if verify(plugin):
        print(f"Codex hook bundle {version} is already installed and trusted.")
    else:
        _select(plugin)
        if not verify(plugin):
            raise ValueError(f"Codex hook bundle {version} did not activate")
        print(f"Activated Codex hook bundle {version}.")

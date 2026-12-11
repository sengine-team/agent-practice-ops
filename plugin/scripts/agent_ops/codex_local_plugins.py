"""Find the source tree an owner-local Codex plugin was installed from.

Codex lists each marketplace in ``$CODEX_HOME/config.toml`` under ``[marketplaces.<name>]``. A
``local`` one names a folder whose ``.agents/plugins/marketplace.json`` gives each plugin's folder,
and that folder's ``.codex-plugin/plugin.json`` names its hooks file. A plugin counts as
owner-local only when its marketplace is ``local``, the plugin folder lies inside the marketplace
folder, and the current user owns, and no one else can write, the marketplace folder, the plugin
folder, the three files that decide what is trusted, and every folder between them.
"""

from __future__ import annotations

import json
import os
import re
import tomllib
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

from agent_ops.codex_plugin_tree import ShippedPlugin
from agent_ops.jsontypes import JsonObject, is_list, loads_object

if TYPE_CHECKING:
    from collections.abc import Mapping

MARKETPLACE_FILE = ".agents/plugins/marketplace.json"
PLUGIN_FILE = ".codex-plugin/plugin.json"
DEFAULT_HOOKS_FILE = "hooks/hooks.json"
_AGENT_OPS = re.compile(r"agent-ops@agent-practice-ops-local(?:-[a-f0-9]{64})?")


def managed_agent_ops(plugin_id: str) -> bool:
    """Recognize the legacy and content-addressed Agent Ops selectors."""
    return _AGENT_OPS.fullmatch(plugin_id) is not None


class NotLocalPlugin(ValueError):
    """The plugin is not an enabled plugin from an owner-local marketplace."""


def codex_home(environ: Mapping[str, str] = os.environ) -> Path:
    """``$CODEX_HOME``, or ``~/.codex`` when it is unset."""
    raw = environ.get("CODEX_HOME", "")
    return Path(raw) if raw else Path.home() / ".codex"


def _table(value: object) -> JsonObject:
    return value if isinstance(value, JsonObject) else JsonObject()


def _config(home: Path) -> JsonObject:
    """Codex's config with every table a ``JsonObject``, so type checks narrow it."""
    try:
        raw: dict[str, object] = tomllib.loads(
            (home / "config.toml").read_text(encoding="utf-8")
        )
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise NotLocalPlugin(f"cannot read {home / 'config.toml'}: {exc}") from exc
    return _table(loads_object(json.dumps(raw, default=str)))


def _owned(folder: Path) -> str:
    """Why ``folder`` is not the owner's own, or empty when it is."""
    try:
        info = folder.stat()
    except OSError as exc:
        return f"{folder}: {exc}"
    if info.st_uid != os.getuid():
        return f"{folder} belongs to another user"
    return f"{folder} is writable by others" if info.st_mode & 0o022 else ""


def _json(path: Path) -> JsonObject:
    try:
        found = loads_object(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise NotLocalPlugin(f"cannot read {path}: {exc}") from exc
    if found is None:
        raise NotLocalPlugin(f"{path} is not a JSON object")
    return found


def _relative(text: str, what: str) -> str:
    rel = PurePosixPath(text.removeprefix("./"))
    if rel.is_absolute() or ".." in rel.parts or not rel.parts:
        raise NotLocalPlugin(f"{what} {text!r} is not a path inside the plugin")
    return rel.as_posix()


def _marketplace_root(config: JsonObject, market: str) -> Path:
    entry = _table(_table(config.get("marketplaces")).get(market))
    source = entry.get("source")
    if entry.get("source_type") != "local" or not isinstance(source, str):
        raise NotLocalPlugin(f"marketplace {market} is not a local marketplace")
    if not Path(source).is_absolute():
        raise NotLocalPlugin(f"marketplace {market} source {source} is not absolute")
    return Path(source).resolve()


def _plugin_folder(market_root: Path, name: str) -> Path:
    listing = _json(market_root / MARKETPLACE_FILE).get("plugins")
    for item in listing if is_list(listing) else ():
        if isinstance(item, JsonObject) and item.get("name") == name:
            source = item.get("source")
            rel = source.get("path") if isinstance(source, JsonObject) else None
            if isinstance(rel, str):
                return market_root / _relative(rel, "plugin path")
    raise NotLocalPlugin(f"{market_root / MARKETPLACE_FILE} does not list {name}")


def local_plugin(plugin_id: str, home: Path | None = None) -> ShippedPlugin:
    """The owner-local source of ``plugin_id`` (``name@marketplace``); raise if it has none."""
    name, at, market = plugin_id.partition("@")
    if not (name and at and market):
        raise NotLocalPlugin(f"{plugin_id!r} is not name@marketplace")
    market_root = _marketplace_root(_config(home or codex_home()), market)
    root = _plugin_folder(market_root, name).resolve()
    if not root.is_relative_to(market_root):
        raise NotLocalPlugin(f"{root} lies outside marketplace {market_root}")
    hooks = _json(root / PLUGIN_FILE).get("hooks", DEFAULT_HOOKS_FILE)
    if not isinstance(hooks, str):
        raise NotLocalPlugin(f"{root / PLUGIN_FILE} does not name one hooks file")
    hooks_file = _relative(hooks, "hooks file")
    inside = root.relative_to(market_root)
    files = [f"{inside}/{PLUGIN_FILE}", f"{inside}/{hooks_file}"]
    _require_owned(market_root, [MARKETPLACE_FILE, *files])
    return ShippedPlugin(plugin_id, root, hooks_file)


def _require_owned(top: Path, inside: list[str]) -> None:
    """Raise unless ``top`` and each existing file under it, with its folders, are owned."""
    checked = {top}
    if why := _owned(top):
        raise NotLocalPlugin(why)
    for rel in inside:
        path = (top / rel).resolve()
        if not path.is_relative_to(top):
            raise NotLocalPlugin(f"{top / rel} leads outside {top}")
        for item in (path, *path.parents) if path.exists() else ():
            if item in checked:
                break
            checked.add(item)
            if why := _owned(item):
                raise NotLocalPlugin(why)


def local_plugin_ids(home: Path | None = None) -> list[str]:
    """Every enabled plugin whose marketplace is local, as ``name@marketplace``."""
    config = _config(home or codex_home())
    markets = _table(config.get("marketplaces"))
    local = {m for m, v in markets.items() if _table(v).get("source_type") == "local"}
    return sorted(
        pid
        for pid, entry in _table(config.get("plugins")).items()
        if pid.partition("@")[2] in local and _table(entry).get("enabled") is True
    )

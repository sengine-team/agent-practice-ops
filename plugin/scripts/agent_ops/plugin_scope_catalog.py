from __future__ import annotations

import json
import os
import time
import tomllib
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops.commands import NOT_FOUND, make_runner
from agent_ops.jsontypes import JsonObject, is_list, loads_object

if TYPE_CHECKING:
    from collections.abc import Mapping


class CatalogError(ValueError): ...


CLAUDE_LIST_TIMEOUTS: tuple[float, ...] = (8.0, 15.0, 30.0)
CLAUDE_LIST_PAUSE = 1.0


def launch_env(env: Mapping[str, str]) -> dict[str, str]:
    return {**os.environ, **env}


def config_home(env: Mapping[str, str], key: str, fallback: str) -> Path:
    child = launch_env(env)
    if configured := child.get(key):
        return Path(configured)
    return Path(child.get("HOME") or Path.home()) / fallback


def state_dir(env: Mapping[str, str]) -> Path:
    child = launch_env(env)
    if override := child.get("AGENT_OPS_STATE_DIR", "").strip():
        return Path(override).expanduser()
    if configured := child.get("XDG_STATE_HOME"):
        return Path(configured) / "agent-ops"
    return Path(child.get("HOME") or Path.home()) / ".local" / "state" / "agent-ops"


def read_text(path: Path) -> str | None:
    if not path.is_file():
        return None
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise CatalogError(f"cannot read {path.name}: {exc}") from exc


def json_object(path: Path) -> JsonObject | None:
    text = read_text(path)
    if text is None:
        return None
    parsed = loads_object(text)
    if parsed is None:
        raise CatalogError(f"cannot parse {path.name}")
    return parsed


def live_claude_catalog(env: Mapping[str, str]) -> dict[str, bool]:
    child = launch_env(env)
    configured = child.get("CLAUDE_CONFIG_DIR")
    default = Path(child.get("HOME") or Path.home()) / ".claude"
    if configured and Path(configured) != default:
        return {}
    return {
        plugin_id: row.get("enabled") is True
        for row in _claude_plugin_rows(child)
        if isinstance(row, JsonObject) and isinstance(plugin_id := row.get("id"), str)
    }


def _claude_plugin_rows(env: Mapping[str, str]) -> list[object]:
    """Ask the CLI, allowing longer each time because a busy host answers slowly."""
    detail, attempts = "", 0
    for seconds in CLAUDE_LIST_TIMEOUTS:
        if attempts:
            time.sleep(CLAUDE_LIST_PAUSE)
        attempts += 1
        run = make_runner("claude", seconds=seconds, env=env, inherit_env=False)
        done = run(("plugin", "list", "--json"))
        try:
            raw: object = json.loads(done.stdout, object_pairs_hook=JsonObject)
        except ValueError:
            raw = None
        if done.returncode == 0 and is_list(raw):
            return raw
        said = done.stderr.strip()[-300:] or "no plugin list"
        detail = f"exit {done.returncode}: {said}"
        if done.returncode == NOT_FOUND:
            break
    raise CatalogError(
        f"cannot list Claude plugins after {attempts} attempts: {detail}"
    )


def _plugin_map(raw: JsonObject | None, key: str, name: str) -> JsonObject | None:
    value = raw.get(key) if raw is not None else None
    if value is None:
        return None
    if not isinstance(value, JsonObject):
        raise CatalogError(f"cannot parse {name}")
    return value


def claude_catalog(env: Mapping[str, str]) -> dict[str, bool]:
    root = config_home(env, "CLAUDE_CONFIG_DIR", ".claude")
    catalog = live_claude_catalog(env)
    plugins = _plugin_map(
        json_object(root / "plugins" / "installed_plugins.json"),
        "plugins",
        "installed_plugins.json",
    )
    if plugins is not None:
        catalog.update(dict.fromkeys(plugins, True))
    enabled = _plugin_map(
        json_object(root / "settings.json"), "enabledPlugins", "settings.json"
    )
    if enabled is not None:
        catalog.update({key: value is True for key, value in enabled.items()})
    return catalog


def _codex_cache(home: Path) -> dict[str, bool]:
    root = home / "plugins" / "cache"
    if not root.is_dir():
        return {}
    try:
        return {
            f"{plugin.name}@{market.name}": True
            for market in root.iterdir()
            if market.is_dir()
            for plugin in market.iterdir()
            if plugin.is_dir()
        }
    except OSError as exc:
        raise CatalogError(f"cannot read cache: {exc}") from exc


def codex_catalog(env: Mapping[str, str]) -> dict[str, bool]:
    home = config_home(env, "CODEX_HOME", ".codex")
    catalog = _codex_cache(home)
    text = read_text(home / "config.toml")
    if text is None:
        return catalog
    try:
        raw: dict[str, object] = tomllib.loads(text)
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
        raise CatalogError("cannot parse config.toml") from exc
    parsed = loads_object(json.dumps(raw, default=str))
    plugins = _plugin_map(parsed, "plugins", "config.toml")
    if plugins is not None:
        catalog.update(
            {
                plugin_id: table.get("enabled") is True
                for plugin_id, table in plugins.items()
                if isinstance(table, JsonObject)
            }
        )
    return catalog

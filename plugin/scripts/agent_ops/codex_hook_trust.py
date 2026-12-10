"""Trust agent-ops' own shipped Codex hooks after an install, and no other hook.

Codex keeps hook trust in ``$CODEX_HOME/config.toml`` under ``[hooks.state."<key>"]``, one entry
per hook handler for every session. ``hooks/list`` on ``codex app-server`` reports each hook's
``currentHash`` as ``<definition hash>/<plugin content hash>``. The content hash covers the whole
installed plugin, so every agent-ops update marks all five hooks "modified", and each new Codex
session then stops at "Hooks need review" until someone trusts them.

``trust_shipped_hooks`` trusts an agent-ops hook only when its key, command and source match the
``hooks/codex/hooks.json`` shipped in this plugin, and the installed plugin tree is byte-for-byte
the shipped tree. Any mismatch refuses every write. Trust is written through Codex's own
``config/batchWrite`` and checked again with ``hooks/list``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from agent_ops.codex_plugin_tree import SYMLINK, tree_digest
from agent_ops.jsontypes import JsonObject, is_list, loads_object

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

PLUGIN_ID = "agent-ops@agent-practice-ops-local"
HOOKS_FILE = "hooks/codex/hooks.json"
ROOT_TOKEN = "${CLAUDE_PLUGIN_ROOT}"
PLUGIN_ROOT = Path(__file__).resolve().parents[2]


class AppServer(Protocol):
    """One JSON-RPC request to ``codex app-server``."""

    def request(self, method: str, params: JsonObject) -> JsonObject:
        """Send ``method`` and return its ``result`` object."""
        ...


@dataclass
class TrustReport:
    """What one trust pass found and did."""

    trusted: list[str] = field(default_factory=list)
    already: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    pending: dict[str, str] = field(default_factory=dict)
    hashes: dict[str, str] = field(default_factory=dict)


def _snake(event: str) -> str:
    return re.sub(r"(?<!^)(?=[A-Z])", "_", event).lower()


def _objects(value: object) -> list[JsonObject]:
    return [v for v in value if isinstance(v, JsonObject)] if is_list(value) else []


def shipped_hooks(plugin_root: Path) -> dict[str, str]:
    """Map each shipped hook's Codex key to its command template."""
    data = loads_object((plugin_root / HOOKS_FILE).read_text(encoding="utf-8"))
    events = data.get("hooks") if data is not None else None
    found: dict[str, str] = {}
    for event, groups in events.items() if isinstance(events, JsonObject) else ():
        for g_idx, group in enumerate(_objects(groups)):
            for h_idx, handler in enumerate(_objects(group.get("hooks"))):
                key = f"{PLUGIN_ID}:{HOOKS_FILE}:{_snake(event)}:{g_idx}:{h_idx}"
                found[key] = str(handler.get("command"))
    return found


@dataclass
class _Checker:
    shipped: Mapping[str, str]
    shipped_root: Path
    shipped_tree: Mapping[str, str]
    trees: dict[Path, bool] = field(default_factory=dict)

    def same_tree(self, root: Path) -> bool:
        if root not in self.trees:
            found = tree_digest(root) if root.is_dir() else {}
            self.trees[root] = SYMLINK not in found.values() and (
                found == self.shipped_tree
            )
        return self.trees[root]

    def problem(self, hook: JsonObject) -> str | None:
        key = str(hook.get("key", ""))
        source = Path(str(hook.get("sourcePath", "")))
        if key not in self.shipped or hook.get("source") != "plugin":
            return f"{key}: not a hook this plugin ships"
        if not source.as_posix().endswith(f"/{HOOKS_FILE}"):
            return f"{key}: loaded from {source}, not {HOOKS_FILE}"
        root = source.parents[2]
        if hook.get("command") != self.shipped[key].replace(ROOT_TOKEN, str(root)):
            return f"{key}: command differs from the shipped hook"
        if not self.same_tree(root):
            return f"{key}: installed plugin at {root} differs from {self.shipped_root}"
        if not _usable_hash(hook.get("currentHash")):
            return f"{key}: Codex reported no usable hash"
        return None


def _usable_hash(current: object) -> bool:
    if not isinstance(current, str):
        return False
    definition, slash, content = current.partition("/")
    return bool(definition) and (not slash or bool(content))


def listed_hooks(server: AppServer, cwd: Path) -> list[JsonObject]:
    """Every hook Codex reports for ``cwd``."""
    data = server.request("hooks/list", JsonObject(cwds=[str(cwd)])).get("data")
    return [h for entry in _objects(data) for h in _objects(entry.get("hooks"))]


def plan_trust(hooks: Sequence[JsonObject], plugin_root: Path) -> TrustReport:
    """Sort this plugin's listed hooks into trusted, to trust, and refused."""
    shipped = shipped_hooks(plugin_root)
    checker = _Checker(shipped, plugin_root, tree_digest(plugin_root))
    report = TrustReport()
    ours = [h for h in hooks if h.get("pluginId") == PLUGIN_ID]
    for missing in sorted(set(shipped) - {str(h.get("key")) for h in ours}):
        report.problems.append(f"{missing}: not loaded by Codex")
    for hook in ours:
        key = str(hook.get("key", ""))
        problem = checker.problem(hook)
        if problem is not None:
            report.problems.append(problem)
            continue
        report.hashes[key] = str(hook.get("currentHash"))
        if hook.get("trustStatus") in ("trusted", "managed"):
            report.already.append(key)
        else:
            report.pending[key] = report.hashes[key]
    return report


def trust_edit(pending: Mapping[str, str]) -> JsonObject:
    """The ``config/batchWrite`` params that mark ``pending`` hooks trusted."""
    table = JsonObject()
    for key, current in pending.items():
        definition, _, content = current.partition("/")
        entry = JsonObject(trusted_hash=definition)
        if content:
            entry["trusted_content_hash"] = content
        table[key] = entry
    edit = JsonObject(keyPath="hooks.state", mergeStrategy="upsert", value=table)
    return JsonObject(edits=[edit], reloadUserConfig=False)


def trust_shipped_hooks(
    server: AppServer, plugin_root: Path = PLUGIN_ROOT, *, dry_run: bool = False
) -> TrustReport:
    """Trust this plugin's shipped Codex hooks; refuse all writes on any mismatch."""
    report = plan_trust(listed_hooks(server, plugin_root), plugin_root)
    if report.problems or dry_run or not report.pending:
        return report
    _ = server.request("config/batchWrite", trust_edit(report.pending))
    _confirm(report, plan_trust(listed_hooks(server, plugin_root), plugin_root))
    return report


def _confirm(report: TrustReport, after: TrustReport) -> None:
    """Keep a write only if Codex now trusts the same hash over an unchanged tree."""
    for key, planned in report.pending.items():
        if key in after.already and after.hashes.get(key) == planned:
            report.trusted.append(key)
        else:
            report.problems.append(f"{key}: not trusted after writing {planned}")
    report.problems.extend(after.problems)

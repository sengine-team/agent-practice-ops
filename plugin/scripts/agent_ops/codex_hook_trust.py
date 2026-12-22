"""Trust a local plugin's own shipped Codex hooks after an install, and no other hook.

Codex keeps hook trust in ``$CODEX_HOME/config.toml`` under ``[hooks.state."<key>"]``, one entry
per hook handler for every session. ``hooks/list`` on ``codex app-server`` reports each hook's
``currentHash`` as ``<definition hash>/<plugin content hash>``. The content hash covers the whole
installed plugin, so every update of a plugin marks all its hooks "modified", and each new Codex
session then stops at "Hooks need review" until someone trusts them.

``trust_shipped_hooks`` trusts a plugin's hook only when its key, command and source match the
hooks file shipped in that plugin's source, and the installed plugin tree is byte-for-byte the
source tree. Any mismatch refuses every write for that plugin. Trust is written through Codex's own
``config/batchWrite`` and checked again with ``hooks/list``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from agent_ops.codex_plugin_tree import (
    SYMLINK,
    ShippedPlugin,
    json_objects,
    shipped_hooks,
    tree_digest,
)
from agent_ops.folder_trust_toml import update_codex_toml
from agent_ops.jsontypes import JsonObject

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

PLUGIN_ID = "agent-ops@agent-practice-ops-local"
HOOKS_FILE = "hooks/codex/hooks.json"
ROOT_TOKEN = "${CLAUDE_PLUGIN_ROOT}"
PLUGIN_ROOT = Path(__file__).resolve().parents[2]
TRUSTED = ("trusted", "managed")
AGENT_OPS = ShippedPlugin(PLUGIN_ID, PLUGIN_ROOT, HOOKS_FILE)
__all__ = ("update_codex_toml",)


class AppServer(Protocol):
    """One JSON-RPC request to ``codex app-server``."""

    def request(self, method: str, params: JsonObject) -> JsonObject:
        """Send ``method`` and return its ``result`` object."""
        ...


@dataclass
class TrustReport:
    """What one trust pass found and did.

    ``stale`` holds hooks Codex already trusts that would not pass the checks now, such as when
    the plugin's source moved on after the install. They need no write, so they fail nothing.
    """

    trusted: list[str] = field(default_factory=list)
    already: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    stale: list[str] = field(default_factory=list)
    pending: dict[str, str] = field(default_factory=dict)
    hashes: dict[str, str] = field(default_factory=dict)


@dataclass
class _Checker:
    shipped: Mapping[str, str]
    plugin: ShippedPlugin
    shipped_tree: Mapping[str, str]
    trees: dict[Path, bool] = field(default_factory=dict)

    def same_tree(self, root: Path) -> bool:
        if root not in self.trees:
            found = tree_digest(root) if root.is_dir() and not root.is_symlink() else {}
            self.trees[root] = SYMLINK not in found.values() and (
                found == self.shipped_tree
            )
        return self.trees[root]

    def problem(self, hook: JsonObject) -> str | None:
        key = str(hook.get("key", ""))
        source = Path(str(hook.get("sourcePath", "")))
        if key not in self.shipped or hook.get("source") != "plugin":
            return f"{key}: not a hook this plugin ships"
        hooks_file = self.plugin.hooks_file
        if not source.as_posix().endswith(f"/{hooks_file}"):
            return f"{key}: loaded from {source}, not {hooks_file}"
        root = source.parents[len(Path(hooks_file).parts) - 1]
        if hook.get("command") != self.shipped[key].replace(ROOT_TOKEN, str(root)):
            return f"{key}: command differs from the shipped hook"
        if not self.same_tree(root):
            return f"{key}: installed plugin at {root} differs from {self.plugin.root}"
        if not _usable_hash(hook.get("currentHash")):
            return f"{key}: Codex reported no usable hash"
        return None


def _install_problem(hook: JsonObject, key: str) -> str | None:
    if hook.get("enabled") is not True:
        return f"{key}: Codex did not report hook enablement"
    current = hook.get("currentHash")
    if not isinstance(current, str) or "/" not in current:
        return f"{key}: Codex did not report a plugin content hash"
    return None


def _usable_hash(current: object) -> bool:
    if not isinstance(current, str):
        return False
    definition, slash, content = current.partition("/")
    return bool(definition) and (not slash or bool(content))


def listed_hooks(server: AppServer, cwd: Path) -> list[JsonObject]:
    """Every hook Codex reports for ``cwd``."""
    data = server.request("hooks/list", JsonObject(cwds=[str(cwd)])).get("data")
    return [h for entry in json_objects(data) for h in json_objects(entry.get("hooks"))]


def _record_hook(
    report: TrustReport, checker: _Checker, hook: JsonObject, *, strict: bool
) -> None:
    if hook.get("enabled") is False:
        return
    key = str(hook.get("key", ""))
    install_problem = _install_problem(hook, key) if strict else None
    problem = install_problem or checker.problem(hook)
    already_trusted = hook.get("trustStatus") in TRUSTED
    if problem is not None:
        (report.stale if already_trusted and not strict else report.problems).append(
            problem
        )
        return
    report.hashes[key] = str(hook.get("currentHash"))
    if already_trusted:
        report.already.append(key)
    else:
        report.pending[key] = report.hashes[key]


def plan_trust(
    hooks: Sequence[JsonObject], plugin: ShippedPlugin, *, strict: bool = False
) -> TrustReport:
    """Sort ``plugin``'s listed hooks into trusted, to trust, and refused."""
    shipped = shipped_hooks(plugin)
    checker = _Checker(shipped, plugin, tree_digest(plugin.root))
    report = TrustReport()
    ours = [h for h in hooks if h.get("pluginId") == plugin.plugin_id]
    for missing in sorted(set(shipped) - {str(h.get("key")) for h in ours}):
        report.problems.append(f"{missing}: not loaded by Codex")
    for hook in ours:
        _record_hook(report, checker, hook, strict=strict)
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
    server: AppServer,
    plugin: ShippedPlugin = AGENT_OPS,
    *,
    dry_run: bool = False,
    cwd: Path | None = None,
    strict: bool = False,
) -> TrustReport:
    """Trust ``plugin``'s shipped Codex hooks; refuse all its writes on any mismatch."""
    where = plugin.root if cwd is None else cwd
    plan = partial(plan_trust, plugin=plugin, strict=strict)
    report = plan(listed_hooks(server, where))
    if not dry_run:
        apply_trust_plan(server, where, report, plan)
    return report


def apply_trust_plan(
    server: AppServer,
    cwd: Path,
    report: TrustReport,
    plan: Callable[[Sequence[JsonObject]], TrustReport],
) -> None:
    """Write vetted hashes and verify Codex trusts the same definitions afterward."""
    if report.problems or not report.pending:
        return
    _ = server.request("config/batchWrite", trust_edit(report.pending))
    after = plan(listed_hooks(server, cwd))
    for key, planned in report.pending.items():
        if key in after.already and after.hashes.get(key) == planned:
            report.trusted.append(key)
        else:
            report.problems.append(f"{key}: not trusted after writing {planned}")
    report.problems.extend(after.problems)

"""Assemble and publish the committed runtime needed by the Codex hooks."""

from __future__ import annotations

import ast
import hashlib
import json
import shutil
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING

from agent_ops.codex_hook_trust import HOOKS_FILE
from agent_ops.codex_local_plugins import MARKETPLACE_FILE, PLUGIN_FILE
from agent_ops.codex_plugin_tree import SYMLINK, tree_digest
from agent_ops.jsontypes import loads_object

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
    _ = path.write_text(
        json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )


def build(source: Path, stage: Path, *, skills: bool = False) -> tuple[str, str]:
    """Build a hook-only bundle or ship the skills under an independent version."""
    root = source / "plugin"
    bundle = stage / "plugin"
    files = (
        {
            path.relative_to(root).as_posix()
            for path in (root / "skills").rglob("*")
            if path.is_file()
        }
        if skills
        else _runtime(root)
    )
    for rel in sorted(files):
        dest = bundle / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        _ = shutil.copy2(root / rel, dest)
    manifest = loads_object((root / PLUGIN_FILE).read_text(encoding="utf-8"))
    if manifest is None or not isinstance(manifest.get("version"), str):
        raise ValueError("Missing version in the Codex plugin manifest")
    _ = manifest.pop("hooks" if skills else "skills", None)
    listing = loads_object((source / MARKETPLACE_FILE).read_text(encoding="utf-8"))
    if listing is None:
        raise ValueError("Invalid Codex marketplace manifest")
    _ = listing.pop("name", None)
    fingerprint = json.dumps(
        [listing, manifest, tree_digest(bundle)], sort_keys=True
    ).encode()
    digest = hashlib.sha256(fingerprint).hexdigest()
    market = f"{_MARKET}-skills-{digest}" if skills else f"{_MARKET}-{digest}"
    version = f"{manifest['version']}+local.{digest}"
    manifest["version"] = version
    _write(bundle / PLUGIN_FILE, manifest)

    listing["name"] = market
    _write(stage / MARKETPLACE_FILE, listing)
    return market, version


def publish(source: Path, target: Path) -> None:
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

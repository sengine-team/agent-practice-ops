"""Install immutable providers and recover the precise launcher we replaced."""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

from agent_ops import release_bundle as bundle
from agent_ops.codex_plugin_tree import tree_digest
from agent_ops.jsontypes import JsonObject, loads_object
from agent_ops.release_site_inventory import ENTRY as ENTRY
from agent_ops.release_site_inventory import LAUNCH as LAUNCH
from agent_ops.release_site_inventory import fingerprint as fingerprint
from agent_ops.release_site_inventory import inventory as inventory


def capture(home: Path, artifact: Path) -> JsonObject:
    prior = inventory(home)
    path = artifact.parent / "prior.json"
    bundle.persist(path, bundle.encode(prior))
    if loads_object(path.read_text()) != prior:
        raise ValueError("failed recovery capture")
    return prior


def _switch(link: Path, target: str | None) -> None:
    link.parent.mkdir(parents=True, exist_ok=True)
    if target is None:
        link.unlink(missing_ok=True)
    else:
        with tempfile.TemporaryDirectory(dir=link.parent) as tmp:
            staged = Path(tmp) / "launcher"
            staged.symlink_to(target)
            _ = staged.replace(link)
    fd = os.open(link.parent, os.O_DIRECTORY | os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def verify(home: Path, artifact: Path) -> Path:
    manifest = bundle.read_manifest(artifact)
    commit = bundle.sha(str(manifest["commit"]))
    provider = home / bundle.PROVIDER / commit
    meta = provider.with_suffix(".json")
    if (
        provider.resolve() != provider
        or meta.is_symlink()
        or tree_digest(provider) != manifest["files"]
        or loads_object(meta.read_text()) != manifest
        or (home / LAUNCH).resolve(strict=True) != provider / ENTRY
    ):
        raise ValueError("provider verification failed")
    return provider / ENTRY


def switch(home: Path, artifact: Path, prior: JsonObject) -> Path:
    manifest = bundle.read_manifest(artifact)
    commit = bundle.sha(str(manifest["commit"]))
    base = home / bundle.PROVIDER
    if inventory(home) != prior:
        raise ValueError("changed inventory")
    base.mkdir(mode=0o700, parents=True, exist_ok=True)
    provider = base / commit
    meta = base / f"{commit}.json"
    if not os.path.lexists(provider):
        with tempfile.TemporaryDirectory(dir=base) as tmp:
            staged = bundle.copy_bundle(artifact, Path(tmp) / "stage")
            _ = staged.rename(provider)
    if provider.resolve() != provider or tree_digest(provider) != manifest["files"]:
        raise ValueError("conflicting provider")
    if not os.path.lexists(meta):
        bundle.persist(meta, bundle.encode(manifest))
    if (
        meta.is_symlink()
        or loads_object(meta.read_text()) != manifest
        or inventory(home) != prior
    ):
        raise ValueError("changed release preconditions")
    _switch(home / LAUNCH, str(provider / ENTRY))
    return verify(home, artifact)


def restore(home: Path, artifact: Path, prior: JsonObject) -> None:
    link = home / LAUNCH
    if link.parent.resolve() != link.parent or (
        os.path.lexists(link) and not link.is_symlink()
    ):
        raise ValueError("unmanaged recovery launcher")
    current = str(link.readlink()) if link.is_symlink() else None
    if current != prior["target"]:
        commit = bundle.sha(str(bundle.read_manifest(artifact)["commit"]))
        if current != str(home / bundle.PROVIDER / commit / ENTRY):
            raise ValueError("refusing to overwrite a foreign launcher")
        target = prior["target"]
        if target is not None and not isinstance(target, str):
            raise ValueError("invalid recovery link")
        _switch(home / LAUNCH, target)
    if inventory(home) != prior:
        raise ValueError("recovery mismatch")

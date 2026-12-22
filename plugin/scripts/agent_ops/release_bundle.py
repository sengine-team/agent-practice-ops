"""Build once from committed provider files. Only unpack into a new scratch home."""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import socket
import subprocess
import tarfile
import tempfile
import time
from pathlib import Path

from agent_ops import release_reuse
from agent_ops.codex_plugin_tree import SYMLINK, tree_digest
from agent_ops.jsontypes import JsonObject, loads_object

PROVIDER = Path(".local/share/agent-practices/host-providers/agent-practice-ops")


def sha(value: str) -> str:
    if not re.fullmatch("[0-9a-f]{40}", value):
        raise ValueError("full commit required")
    return value


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def encode(row: object) -> bytes:
    return json.dumps(row, sort_keys=True, separators=(",", ":")).encode() + b"\n"


def persist(path: Path, data: bytes) -> None:
    """Publish immutable receipts without overwriting an existing identity."""
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temp = Path(stream.name)
        try:
            _ = stream.write(data)
            stream.flush()
            temp.chmod(0o400)
            os.fsync(stream.fileno())
            os.link(temp, path)
            fd = os.open(path.parent, os.O_DIRECTORY | os.O_RDONLY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        finally:
            temp.unlink(missing_ok=True)


def _unpack(bundle: bytes, target: Path) -> dict[str, str]:
    raw = subprocess.run(
        ["zstd", "-qd", "-c"], input=bundle, stdout=subprocess.PIPE, check=True
    ).stdout
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as archive:
        for item in archive:
            path = Path(item.name)
            if not path.parts or not (item.isdir() or item.isreg()):
                raise ValueError("unexpected bundle entry")
            if (
                path.parts[0] not in (".agents", ".claude-plugin", "plugin")
                or ".." in path.parts
                or "__pycache__" in path.parts
                or path.suffix == ".pyc"
            ):
                raise ValueError("unexpected bundle entry")
        archive.extractall(target, filter="data")
    files = tree_digest(target)
    if SYMLINK in files.values() or not files.get(
        "plugin/scripts/agent-ops", ""
    ).endswith(":x"):
        raise ValueError("invalid provider tree")
    return files


def read_manifest(bundle: Path) -> JsonObject:
    manifest = loads_object(bundle.with_name("manifest.json").read_text())
    if not manifest or bundle.name != f"release-{sha(str(manifest['commit']))}.tar.zst":
        raise ValueError("incorrect release identity")
    return manifest


def build(repo: Path, store: Path, commit: str) -> Path:
    commit = sha(commit)
    root = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "--show-toplevel"],
        stdout=subprocess.PIPE,
        text=True,
        check=True,
    ).stdout.strip()
    git = ["git", "--no-replace-objects", "-C", root]
    if (
        subprocess.run(
            [*git, "cat-file", "-t", commit], stdout=subprocess.PIPE, check=True
        ).stdout
        != b"commit\n"
    ):
        raise ValueError("expected commit object")
    _ = subprocess.run(
        [*git, "merge-base", "--is-ancestor", commit, "refs/remotes/origin/master"],
        check=True,
    )
    source = subprocess.run(
        [
            *git,
            "archive",
            "--format=tar",
            commit,
            ".claude-plugin",
            ".agents/plugins",
            "plugin",
        ],
        check=True,
        stdout=subprocess.PIPE,
    ).stdout
    with release_reuse.building(store, commit):
        return _publish(store, commit, source)


def _publish(store: Path, commit: str, source: bytes) -> Path:
    destination = store / commit
    bundle = destination / f"release-{commit}.tar.zst"
    if destination.exists():
        release_reuse.verify(bundle, source, read_manifest(bundle))
        return bundle
    blob = subprocess.run(
        ["zstd", "-q", "-c", "-T1"], input=source, stdout=subprocess.PIPE, check=True
    ).stdout
    with tempfile.TemporaryDirectory(dir=store) as scratch:
        work = Path(scratch)
        files = _unpack(blob, work / "tree")
        manifest = JsonObject(
            commit=commit,
            digest=digest(blob),
            files=files,
            builder=socket.gethostname(),
            created=time.time(),
        )
        stage = work / "stage"
        stage.mkdir()
        persist(stage / bundle.name, blob)
        persist(stage / "manifest.json", encode(manifest))
        stage.rename(destination)
    return bundle


def copy_bundle(bundle: Path, root: Path) -> Path:
    """Stage a provider and its CLI. Never touch an existing home or run candidate code."""
    if (
        not root.is_absolute()
        or root.resolve() != root
        or os.path.lexists(root)
        or root == Path.home()
    ):
        raise ValueError("--root requires an absent absolute scratch directory")
    manifest = read_manifest(bundle)
    blob = bundle.read_bytes()
    if digest(blob) != manifest["digest"]:
        raise ValueError("bundle digest mismatch")
    commit = sha(str(manifest["commit"]))
    with tempfile.TemporaryDirectory(dir=root.parent) as scratch:
        stage = Path(scratch) / "home"
        provider = stage / PROVIDER / commit
        provider.mkdir(mode=0o700, parents=True)
        if _unpack(blob, provider) != manifest["files"]:
            raise ValueError("provider files do not match manifest")
        persist(provider.parent / f"{commit}.json", encode(manifest))
        launcher = stage / ".local/bin/agent-ops"
        launcher.parent.mkdir()
        launcher.symlink_to(
            os.path.relpath(provider / "plugin/scripts/agent-ops", launcher.parent)
        )
        if not launcher.is_file():
            raise ValueError("invalid launcher")
        stage.rename(root)
    return root / PROVIDER / commit


def version() -> JsonObject:
    provider = Path(__file__).resolve().parents[3]
    meta = provider.parent / f"{provider.name}.json"
    if not re.fullmatch("[0-9a-f]{40}", provider.name):
        return JsonObject(commit=None, digest=None)
    if not meta.is_file():
        # The host installer names each verified snapshot after its commit.
        installed = provider.parent.parts[-3:] == PROVIDER.parts[-3:]
        return JsonObject(commit=provider.name if installed else None, digest=None)
    record = loads_object(meta.read_text())
    if (
        not record
        or record["commit"] != provider.name
        or record["files"] != tree_digest(provider)
    ):
        raise ValueError("release metadata differs from installed snapshot")
    return JsonObject(commit=provider.name, digest=record["digest"])

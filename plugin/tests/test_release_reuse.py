"""Concurrent workers share one verified bundle and reject altered inputs."""

from __future__ import annotations

import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from agent_ops import release_bundle


def test_concurrent_reuse(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = Path(__file__).resolve().parents[2]
    checkout = tmp_path / "source"
    _ = subprocess.run(
        [
            "git",
            "clone",
            "--quiet",
            "--shared",
            "--no-checkout",
            str(repo),
            str(checkout),
        ],
        check=True,
    )
    # A branch checkout has no local master for the clone to track.
    _ = subprocess.run(
        [
            "git",
            "-C",
            str(checkout),
            "update-ref",
            "refs/remotes/origin/master",
            "HEAD",
        ],
        check=True,
    )
    commit = subprocess.check_output(
        ["git", "-C", str(checkout), "rev-parse", "origin/master"], text=True
    ).strip()
    store = tmp_path / "store"
    unpack = release_bundle._unpack
    calls: list[int] = []

    def counted(blob: bytes, target: Path) -> dict[str, str]:
        calls.append(1)
        return unpack(blob, target)

    monkeypatch.setattr(release_bundle, "_unpack", counted)
    with ThreadPoolExecutor(2) as pool:
        jobs = [
            pool.submit(release_bundle.build, checkout, store, commit) for _ in range(2)
        ]
        first, second = (job.result() for job in jobs)
    assert first == second
    assert calls == [1]
    manifest = first.parent / "manifest.json"
    original = manifest.read_bytes()
    row = release_bundle.read_manifest(first)
    row["files"] = {}
    manifest.chmod(0o600)
    _ = manifest.write_bytes(release_bundle.encode(row))
    with pytest.raises(ValueError, match="manifest"):
        _ = release_bundle.build(checkout, store, commit)
    _ = manifest.write_bytes(original)
    first.chmod(0o600)
    _ = first.write_bytes(b"bad")
    with pytest.raises(ValueError, match="digest"):
        _ = release_bundle.build(checkout, store, commit)

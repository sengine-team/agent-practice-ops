"""Inspect a copied provider in a disposable HOME and use a fake peer transport."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from typing import TYPE_CHECKING

from agent_ops import cli, release_bundle, release_inspect, release_receipts
from agent_ops.codex_plugin_tree import tree_digest
from agent_ops.commands import CommandResult
from agent_ops.jsontypes import JsonObject

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    import pytest
    from agent_ops.commands import Runner


def test_probe_and_drift(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    host = "server"
    commit = "a" * 40
    store = tmp_path / "agent-practices/releases" / commit
    store.mkdir(parents=True)
    blob = b"isolated"
    digest = release_bundle.digest(blob)
    _ = (store / f"release-{commit}.tar.zst").write_bytes(blob)
    provider = tmp_path / release_bundle.PROVIDER / commit
    script = provider / "plugin/scripts/agent-ops"
    script.parent.mkdir(parents=True)
    _ = script.write_text(f"""import json
print(json.dumps(dict(commit='{commit}',digest='{digest}')))
""")
    script.chmod(0o700)
    link = tmp_path / "bin/agent-ops"
    link.parent.mkdir()
    link.symlink_to(script)
    files = tree_digest(provider)
    metadata = json.dumps({"commit": commit, "digest": digest, "files": files})
    _ = (provider.parent / f"{commit}.json").write_text(metadata)
    _ = (store / "manifest.json").write_text(metadata)
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    state = tmp_path / "agent-ops/releases"
    row = JsonObject(
        commit=commit,
        digest=digest,
        host=host,
        transport="live",
        approval="owner",
        recovery="snapshot",
        activation="id",
        live_receipt="live-proof",
        candidate_receipt="ci",
        contract="checks",
        resolution=str(script.relative_to(tmp_path)),
    )
    for result in ("pending", "verified"):
        _ = release_receipts.record(
            state, release_receipts.Receipt(host, "install", result, "attempt"), row
        )
    _ = (state / "activation.json").write_text(
        json.dumps(JsonObject(row, marker="attempt", sequence=2))
    )
    monkeypatch.setattr(release_inspect.socket, "gethostname", lambda: "workstation")

    def fake(program: str, *, seconds: float) -> Runner:
        assert program == "peer-ssh"

        def run(args: Sequence[str]) -> CommandResult:
            assert host == args[-2]
            assert "StrictHostKeyChecking=yes" in args
            import shlex

            argv = shlex.split(args[-1])
            argv[0] = sys.executable
            argv[3] = "import socket; socket.gethostname=lambda: 'server'\n" + argv[3]
            result = subprocess.run(
                argv,
                env={**os.environ, "HOME": str(tmp_path), "PATH": str(link.parent)},
                capture_output=True,
                text=True,
                check=False,
                timeout=seconds,
            )
            return CommandResult(result.returncode, result.stdout, result.stderr)

        return run

    monkeypatch.setattr(release_inspect, "make_runner", fake)
    command = ["release", "verify", "--host", host, "--release", commit]
    assert cli.main(command) == 0
    assert release_receipts.read(state, sync=True)[-1]["result"] == "pass"
    assert cli.main(["release", "drift", "--host", host]) == 0
    marker = state / "activation.json"
    saved = marker.read_text()
    _ = marker.write_text(saved.replace('"live"', '"fixture"'))
    assert cli.main(command) == 1
    _ = marker.write_text(saved)
    _ = script.write_text("raise SystemExit(1)")
    assert cli.main(["release", "drift", "--host", host]) == 1
    assert cli.main(command) == 1
    assert release_receipts.read(state, sync=True)[-1]["result"] == "failed"
    link.unlink()
    assert cli.main(command) == 1

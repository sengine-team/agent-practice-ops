"""Exercise release storage and interrupted activation in disposable roots."""

from __future__ import annotations

import subprocess
import time
from contextlib import nullcontext
from pathlib import Path

import pytest
from agent_ops import release_bundle, release_lifecycle, release_receipts
from agent_ops.jsontypes import JsonObject


def test_inventory_and_order_for_four_host_profiles() -> None:
    assert release_receipts.hosts("all") == (
        "server",
        "laptop-2",
        "laptop",
        "workstation",
    )
    with pytest.raises(ValueError, match="unknown release host"):
        _ = release_receipts.hosts("local")


def test_release_hosts_come_from_local_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    config = tmp_path / "agent-ops/config.toml"
    config.parent.mkdir()
    _ = config.write_text(
        '[release_hosts]\nzeta = "legacy-copy"\nalpha = "full-providers"\n', "utf-8"
    )
    assert release_receipts.hosts("all") == ("zeta", "alpha")
    with pytest.raises(ValueError, match="unknown release host"):
        _ = release_receipts.hosts("workstation")
    for broken in ('[release_hosts]\nzeta = "unknown"\n', "[release_hosts\n"):
        _ = config.write_text(broken, "utf-8")
        assert "zeta" not in release_receipts.profiles()


def test_reachable_commit_and_repeat_build(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    origin = Path(__file__).resolve().parents[2]
    _ = subprocess.run(
        ["git", "clone", "-q", "--shared", "--no-checkout", str(origin), str(repo)],
        check=True,
    )
    # A branch checkout has no local master for the clone to track.
    _ = subprocess.run(
        ["git", "-C", str(repo), "update-ref", "refs/remotes/origin/master", "HEAD"],
        check=True,
    )
    sha = subprocess.check_output(
        ["git", "-C", str(repo), "rev-parse", "origin/master"], text=True
    ).strip()
    store = tmp_path / "agent-practices/releases"
    artifact = release_bundle.build(repo, store, sha)
    assert release_bundle.build(repo, store, sha) == artifact
    from agent_ops import cli

    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    command = ["release", "rehearse", "--host", "all", "--release", sha]
    assert cli.main([*command, "--offline"]) == 0
    state = tmp_path / "agent-ops/releases"
    events = release_receipts.read(state, sync=True)
    assert [event["host"] for event in events] == list(release_receipts.profiles())
    for event in events:
        assert event["result"] == "offline-copy-only"
        assert event["isolated_host"] is False
        fixture = event["fixture"]
        assert isinstance(fixture, JsonObject)
        assert fixture["restored"] is True
    assert cli.main(command) == 1
    assert len(release_receipts.read(state, sync=True)) == 5
    home = tmp_path / "empty"
    _ = subprocess.run(
        [
            "bash",
            str(origin / "scripts/install.bash"),
            "--bundle",
            str(artifact),
            "--root",
            str(home),
        ],
        check=True,
    )
    assert (home / ".local/bin/agent-ops").resolve(
        strict=True
    ) == home / release_bundle.PROVIDER / sha / "plugin/scripts/agent-ops"
    with pytest.raises(ValueError, match="absent"):
        _ = release_bundle.copy_bundle(artifact, home)


def test_reconcile_pending_replayed_and_out_of_order_events(tmp_path: Path) -> None:
    host = "workstation"
    details = JsonObject(
        commit="sha", digest="bundle", approval="approved", recovery="manifest"
    )
    pending = release_receipts.record(
        tmp_path, release_receipts.Receipt(host, "install", "pending", "id"), details
    )
    assert (
        release_receipts.reconcile(host, [pending], "sha", None, 1)["verdict"]
        == "pending"
    )
    details.update(
        activation="1",
        resolution="2",
        live_receipt="3",
        candidate_receipt="4",
        contract="5",
    )
    done = release_receipts.record(
        tmp_path, release_receipts.Receipt(host, "install", "verified", "id"), details
    )
    probe = JsonObject(details, timestamp=1, sequence=2, marker="id")
    assert release_receipts.reconcile(host, [done, pending, done], "sha", probe, 2)[
        "eligible"
    ]
    assert not release_receipts.reconcile(host, [done], "sha", probe, 2)["eligible"]
    assert not release_receipts.reconcile(host, [pending, done], "sha", probe, 902)[
        "eligible"
    ]
    for _ in range(2):
        assert release_receipts.read(tmp_path, sync=True) == [pending, done]


def test_isolation_and_recovery_matrix(tmp_path: Path) -> None:
    scope = JsonObject(
        commit="sha",
        digest="bundle",
        contract="contract",
        candidate_receipt="receipt",
        installer="installer",
    )
    inventory = JsonObject()
    rehearsals = JsonObject()
    for host, profile in release_receipts.profiles().items():
        inventory[host] = "initial"
        rehearsals[host] = JsonObject(
            scope,
            before="initial",
            host=host,
            profile=profile,
            result="pass",
            timestamp=time.time(),
            event=host,
        )
    scope.update(
        recovery="manifest",
        delivers=["none"],
        inventory=inventory,
        rehearsals=rehearsals,
    )
    decision = JsonObject(
        approved=release_lifecycle.consent_key(scope),
        owner_record="yes",
        holds_cleared=True,
    )
    changed: list[str] = []

    def activate() -> None:
        changed.append("partial")

    def snapshot() -> str:
        return "changed" if changed else "initial"

    def run() -> str:
        return release_lifecycle.transaction(
            tmp_path,
            "workstation",
            "install",
            scope,
            release_lifecycle.Operations(
                nullcontext(),
                lambda: decision,
                snapshot,
                activate,
                JsonObject,
                changed.clear,
            ),
        )

    assert run() == "rolled-back"
    assert not changed
    decision["holds_cleared"] = False
    with pytest.raises(ValueError, match="clearance"):
        _ = run()
    assert not changed

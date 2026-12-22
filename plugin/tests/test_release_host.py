"""Replay the live wire contract with isolated homes and stub site operations."""

from __future__ import annotations

import fcntl
from typing import TYPE_CHECKING

import pytest
from agent_ops import release_bundle as bundle
from agent_ops import release_host as receiver
from agent_ops import (
    release_host_evidence,
    release_host_request,
    release_lifecycle,
    release_prepare,
    release_receipts,
    release_rollout,
)
from agent_ops.jsontypes import JsonObject, loads_object

if TYPE_CHECKING:
    from pathlib import Path


def _phase_reply(
    home: Path, target: str, phase: str, data: JsonObject, failure: str
) -> JsonObject:
    if phase == "rehearse":
        return JsonObject(
            profile=release_receipts.profiles()[target],
            isolated=True,
            worker_smoke=True,
            recovery_checked=True,
            unchanged_live_state=True,
            tree_verified=True,
            before="before",
            recovery="backup",
            contract="contract",
            installer="installer",
            candidate_receipt="candidate",
        )
    if data["action"] != "authorize":
        with (
            (home / ".local/state/update-rollout/update.lock").open("rb") as fd,
            pytest.raises(BlockingIOError),
        ):
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    if phase in ("authorize", "authorize-restore"):
        scope = JsonObject(
            {
                k: v
                for k, v in data.items()
                if k not in {"action", "attempt", "host", "sequence", "approval"}
            }
        )
        held = failure == "hold" and data["action"] == "install"
        blocked = failure == "restore-hold" and phase == "authorize-restore"
        return JsonObject(
            approved=release_lifecycle.consent_key(scope),
            owner_record="owner",
            holds_cleared=not held and not blocked,
        )
    if phase == "capture":
        return JsonObject(
            recovery_checked=True,
            candidate_verified=True,
            origin_verified=True,
            baseline_verified=True,
            before="changed" if failure == "changed" else "before",
            recovery="backup",
        )
    if phase == "activate":
        return JsonObject(activated=True)
    if phase == "verify":
        return JsonObject(
            data,
            live_verified=failure not in ("verify", "restore-hold"),
            worker_smoke=True,
            tree_verified=True,
            resolution="launcher",
            activation="ok",
            live_receipt="live",
        )
    assert phase == "restore"
    return JsonObject(restored=True, observed="before")


@pytest.mark.parametrize(
    ("operation", "failure"),
    [
        ("install", case)
        for case in (
            "",
            "hold",
            "changed",
            "verify",
            "restore-hold",
            "tampered",
            "replay",
        )
    ]
    + [("rollback", "")],
)
def test_receiver(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, operation: str, failure: str
) -> None:
    hosts = tuple(release_receipts.profiles())
    targets = hosts if operation == "install" else hosts[1:2]
    state = tmp_path / "controller"
    commit = "a" * 40
    blob = b"release"
    digest = bundle.digest(blob)
    artifact = tmp_path / f"release-{commit}.tar.zst"
    _ = artifact.write_bytes(blob)
    _ = (tmp_path / "manifest.json").write_bytes(
        bundle.encode({"commit": commit, "digest": digest})
    )
    calls: list[str] = []
    replies: list[JsonObject] = []
    target = targets[0]
    marker = tmp_path / target / ".local/state/agent-ops/releases/activation.json"
    marker.parent.mkdir(parents=True)
    _ = marker.write_text("original")

    def operator(phase: str, data: JsonObject, path: Path) -> JsonObject:
        calls.append(phase)
        assert path.read_bytes() == blob
        return _phase_reply(tmp_path / target, target, phase, data, failure)

    def driver(host: str, data: JsonObject) -> JsonObject:
        nonlocal target
        target = host
        if failure == "tampered" and data["action"] == "install":
            staged = next((tmp_path / host).rglob("*.tar.zst"))
            staged.chmod(0o600)
            _ = staged.write_bytes(b"changed")
        packet = loads_object(bundle.encode(data).decode())
        assert packet is not None
        reply = loads_object(bundle.encode(receiver.receive(packet)).decode())
        assert reply is not None
        for key in ("host", "commit", "digest", "attempt", "action", "transport"):
            assert reply[key] == data[key]
        if data["action"] == operation:
            replies.append(reply)
            if failure == "replay":
                with pytest.raises(ValueError, match="consumed"):
                    _ = receiver.receive(data)
        return reply

    monkeypatch.setattr(receiver, "_home", lambda: tmp_path / target)
    monkeypatch.setattr(release_host_request.socket, "gethostname", lambda: target)
    monkeypatch.setattr(receiver, "_operator", operator)
    monkeypatch.setattr(release_host_evidence, "_operator", operator)
    monkeypatch.setattr(release_rollout, "request", driver)
    monkeypatch.setattr(release_prepare, "request", driver)

    def run() -> None:
        release_rollout.rollout(
            state,
            release_rollout.Request(artifact, ["none"], targets, operation, "owner"),
            lambda _host, _sha: True,
        )

    if failure in ("", "replay"):
        run()
        assert [row["host"] for row in replies] == list(targets)
        assert calls.count("rehearse") == len(hosts)
        current = loads_object(marker.read_text())
        assert current is not None
        assert current["marker"] == replies[0]["attempt"]
        assert current["sequence"] == 3
        return
    with pytest.raises(
        ValueError, match=r"authorization|changed host|deployment|mismatched rehearsal"
    ):
        run()
    assert marker.read_text() == "original"
    if failure == "verify":
        assert replies[0]["result"] == "rolled-back"
    elif failure == "restore-hold":
        assert replies[0]["result"] == "broken"
        assert "restore" not in calls
    else:
        assert "activate" not in calls


def test_unknown_receiver_and_missing_operator(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(ValueError, match="host"):
        _ = receiver.receive(JsonObject(host="foreign"))
    monkeypatch.setattr(release_host_request, "SITE", tmp_path / "missing")
    with pytest.raises(FileNotFoundError):
        _ = receiver._operator("activate", JsonObject(), tmp_path)

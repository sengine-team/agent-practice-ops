"""Isolated transport replay for fleet order and interrupted deployment."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from agent_ops import (
    release_bundle,
    release_lifecycle,
    release_prepare,
    release_receipts,
    release_rollout,
)
from agent_ops.jsontypes import JsonObject

if TYPE_CHECKING:
    from pathlib import Path


def _reply(tmp_path: Path, host: str, data: JsonObject, failure: str) -> JsonObject:
    hosts = tuple(release_receipts.profiles())
    action = str(data["action"])
    if action == "rehearse":
        return JsonObject(
            result="pass",
            profile=release_receipts.profiles()[host],
            isolated=True,
            worker_smoke=True,
            recovery_checked=True,
            unchanged_live_state=True,
            before="before",
            recovery="copy",
            contract="checks",
            installer="installer",
            candidate_receipt=release_bundle.digest(
                (tmp_path / "manifest.json").read_bytes()
            ),
        )
    if action == "authorize":
        scope = JsonObject(
            {
                k: v
                for k, v in data.items()
                if k not in {"host", "attempt", "action", "approval"}
            }
        )
        return JsonObject(
            approved=release_lifecycle.consent_key(scope),
            holds_cleared=not (failure == "authorization" and host == hosts[-1]),
            owner_record="owner-approved",
        )
    if host == hosts[1]:
        if failure == "disconnect":
            raise OSError("lost reply")
        if failure == "rollback":
            return JsonObject(result="rolled-back", restored=True)
    return JsonObject(
        data,
        result="verified",
        activation="active",
        resolution="verified-path",
        live_receipt="pass",
    )


@pytest.mark.parametrize("failure", ["", "authorization", "rollback", "disconnect"])
def test_rollout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str) -> None:
    hosts = tuple(release_receipts.profiles())
    artifact = tmp_path / ("release-" + "a" * 40 + ".tar.zst")
    _ = artifact.write_bytes(b"data")
    _ = (tmp_path / "manifest.json").write_bytes(
        release_bundle.encode(
            {"commit": "a" * 40, "digest": release_bundle.digest(b"data")}
        )
    )
    state = tmp_path / "state"
    actions: list[tuple[str, str]] = []

    def driver(host: str, data: JsonObject) -> JsonObject:
        action = str(data["action"])
        actions.append((action, host))
        return _reply(tmp_path, host, data, failure)

    monkeypatch.setattr(release_rollout, "request", driver)
    monkeypatch.setattr(release_prepare, "request", driver)

    def run() -> None:
        release_rollout.rollout(
            state,
            release_rollout.Request(
                artifact, ["none"], hosts, "install", "owner-approved"
            ),
            lambda _host, _commit: True,
        )

    if failure:
        with pytest.raises((OSError, ValueError)):
            run()
    else:
        run()
    assert actions[:8] == [(a, h) for a in ("rehearse", "authorize") for h in hosts]
    expected = {"authorization": 0, "rollback": 2, "disconnect": 2, "": 4}[failure]
    assert actions[8:] == [("install", h) for h in hosts[:expected]]
    if failure == "disconnect":
        with pytest.raises(ValueError, match="interrupted"):
            run()
    if failure == "rollback":
        events = release_receipts.read(state, sync=True)
        assert [row for row in events if row["host"] == hosts[1]][-1][
            "result"
        ] == "rolled-back"

    if failure == "authorization":
        actions.clear()
        failure = ""
        run()
        assert actions == [(a, h) for a in ("authorize", "install") for h in hosts]
        _ = artifact.write_bytes(b"changed")
        with pytest.raises(ValueError, match="proposal changed"):
            run()

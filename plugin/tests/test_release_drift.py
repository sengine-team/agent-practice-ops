"""Release drift gates dispatch hosts and raises the nightly alert."""

from __future__ import annotations

import json
import time
from typing import TYPE_CHECKING

import pytest
from agent_ops import (
    briefs,
    cli,
    offload,
    release_bundle,
    release_inspect,
    release_receipts,
)
from agent_ops.jsontypes import JsonObject

if TYPE_CHECKING:
    from pathlib import Path

COMMIT = "a" * 40
_HOSTS = """\
[[offload]]
name = "{name}"
ssh_host = "{name}"
herdr_machine = "{name}"
cpu_cores = 8
ram_gb = 64
repo_root = "/srv/app"
workload_classes = ["ci", "review"]
"""


@pytest.fixture
def state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for key in ("XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_CONFIG_HOME"):
        monkeypatch.setenv(key, str(tmp_path / key))
    monkeypatch.setenv("AGENT_OPS_STATE_DIR", str(tmp_path / "state"))
    hosts = tmp_path / "XDG_CONFIG_HOME/agent-practice/host.toml"
    hosts.parent.mkdir(parents=True)
    _ = hosts.write_text(
        _HOSTS.format(name="server") + _HOSTS.format(name="spare"), encoding="utf-8"
    )
    ok = offload.ProbeResult(True, 1.0, 1.0, 0, "")
    monkeypatch.setattr(offload, "probe_host", lambda *_a: ok)
    return tmp_path / "XDG_STATE_HOME/agent-ops/releases"


def _publish(tmp_path: Path) -> JsonObject:
    """Store a bundle and return the live evidence a matching host reports."""
    blob = b"bundle"
    files: dict[str, str] = {}
    digest = release_bundle.digest(blob)
    store = tmp_path / "XDG_DATA_HOME/agent-practices/releases" / COMMIT
    store.mkdir(parents=True)
    _ = (store / f"release-{COMMIT}.tar.zst").write_bytes(blob)
    _ = (store / "manifest.json").write_text(
        json.dumps({"commit": COMMIT, "digest": digest, "files": files}),
        encoding="utf-8",
    )
    return JsonObject(
        commit=COMMIT,
        digest=digest,
        tree=release_bundle.digest(release_bundle.encode(files)),
        checked=True,
        transport="live",
        activation="id",
        resolution="path",
        contract="checks",
        live_receipt="proof",
        candidate_receipt="ci",
    )


def _install(state: Path, host: str, evidence: JsonObject, *results: str) -> None:
    row = JsonObject(evidence, host=host, approval="owner", recovery="snapshot")
    for result in results:
        _ = release_receipts.record(
            state, release_receipts.Receipt(host, "install", result, f"a-{host}"), row
        )


def _probes(
    monkeypatch: pytest.MonkeyPatch, seen: dict[str, JsonObject | None]
) -> None:
    def observe(host: str, *_pin: str) -> JsonObject | None:
        found = seen.get(host)
        if found is None:
            return None
        return JsonObject(found, host=host, timestamp=time.time())

    monkeypatch.setattr(release_inspect, "observe", observe)


def _alerts() -> list[str]:
    return [item.title for item in briefs.list_briefs("agent-practice")]


def test_rollout_invalidates_dispatch_and_nightly_reports_drift(
    state: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    evidence = _publish(tmp_path)
    current = JsonObject(evidence, sequence=2, marker="a-server")
    _install(state, "server", evidence, "pending", "verified")
    _probes(monkeypatch, {"server": current})
    nightly = ["maintenance", "run", "--all"]

    assert offload.placement("server", "review", "review").remote
    assert offload.placement("server", "review", "review").error == ""
    assert cli.main(nightly) == 0
    assert _alerts() == []

    _install(state, "server", evidence, "pending")
    refused = offload.placement("server", "review", "review")
    assert "release drift: server is pending" in refused.error
    chosen = offload.placement("offload", "review", "review")
    assert (chosen.error, chosen.host and chosen.host.name) == ("", "spare")
    assert "server is pending" in capsys.readouterr().err

    _probes(monkeypatch, {"server": JsonObject(absent=True, transport="live")})
    _install(state, "server", evidence, "verified")
    assert cli.main(nightly) == 0
    assert cli.main(nightly) == 0
    assert _alerts() == ["Release drift: server is missing"]


def test_unreachable_host_is_not_offered_and_raises_no_alert(
    state: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install(state, "server", _publish(tmp_path), "pending", "verified")

    def observe(*_args: str) -> JsonObject | None:
        raise OSError("no route")

    monkeypatch.setattr(release_inspect, "observe", observe)

    assert "server is unreachable" in offload.placement("server", "ci", "ci").error
    chosen = offload.placement("offload", "review", "review")
    assert chosen.host is not None
    assert chosen.host.name == "spare"
    assert cli.main(["maintenance", "run", "--all"]) == 0
    assert _alerts() == []


def test_without_a_release_no_host_is_probed(
    state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    del state
    monkeypatch.setattr(release_inspect, "observe", pytest.fail)

    assert offload.placement("server", "review", "review").error == ""
    assert cli.main(["maintenance", "run", "--all"]) == 0
    assert _alerts() == []


def test_drifted_host_is_refused_and_alerted(
    state: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    evidence = _publish(tmp_path)
    _install(state, "server", evidence, "pending", "verified")
    changed = JsonObject(evidence, sequence=2, marker="a-server", activation="other")
    _probes(monkeypatch, {"server": changed})

    assert "server is drifted" in offload.placement("server", "ci", "ci").error
    assert cli.main(["maintenance", "run", "--all"]) == 0
    assert _alerts() == ["Release drift: server is drifted"]


def test_a_slightly_fast_host_clock_stays_current(
    state: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    evidence = _publish(tmp_path)
    _install(state, "server", evidence, "pending", "verified")
    ahead = JsonObject(evidence, sequence=2, marker="a-server", host="server")
    monkeypatch.setattr(
        release_inspect,
        "observe",
        lambda *_a: JsonObject(ahead, timestamp=time.time() + 2),
    )

    assert offload.placement("server", "ci", "ci").error == ""


def test_dispatch_probe_is_short_and_skips_an_unreachable_host(
    state: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install(state, "server", _publish(tmp_path), "pending", "verified")
    limits: list[float] = []
    monkeypatch.setattr(
        release_inspect,
        "observe",
        lambda *_a: limits.append(release_inspect.PROBE_SECONDS.get()),
    )
    _ = offload.placement("server", "ci", "ci")
    down = offload.ProbeResult(False, 0.0, 0.0, 0, "ssh failed")
    monkeypatch.setattr(offload, "probe_host", lambda *_a: down)

    error = offload.placement("server", "ci", "ci").error

    assert error == "offload host 'server' is unreachable"
    assert limits == [8.0]


def test_an_unlisted_host_is_offered_with_a_warning(
    state: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _install(state, "server", _publish(tmp_path), "pending", "verified")

    assert offload.placement("spare", "ci", "ci").error == ""
    assert "spare is in no release_hosts entry" in capsys.readouterr().err

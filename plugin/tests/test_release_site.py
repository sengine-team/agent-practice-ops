"""Verify host behavior using disposable provider trees and isolated policy fixtures."""

from __future__ import annotations

import io
import os
import tarfile
import time
from types import SimpleNamespace
from typing import TYPE_CHECKING

import pytest
from agent_ops import release_bundle as bundle
from agent_ops import (
    release_host,
    release_host_evidence,
    release_lifecycle,
    release_prepare,
    release_receipts,
    release_rollout,
    release_site_decision,
    release_site_verify,
)
from agent_ops import release_site as site
from agent_ops import release_site_files as files
from agent_ops.jsontypes import JsonObject

if TYPE_CHECKING:
    from pathlib import Path


@pytest.fixture
def artifact(tmp_path: Path) -> Path:
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w") as archive:
        entry = tarfile.TarInfo(str(files.ENTRY))
        entry.mode = 0o755
        entry.size = 4
        archive.addfile(entry, io.BytesIO(b"test"))
    return bundle._publish(tmp_path, "a" * 40, stream.getvalue())


@pytest.mark.parametrize("layout", ["absent", "relative", "absolute"])
def test_recovery(tmp_path: Path, artifact: Path, layout: str) -> None:
    home = tmp_path / "home"
    link = home / files.LAUNCH
    link.parent.mkdir(parents=True)
    if layout != "absent":
        old = link.with_name("old")
        _ = old.write_bytes(b"prior")
        link.symlink_to(old if layout == "absolute" else old.name)
    prior = files.capture(home, artifact)
    assert files.switch(home, artifact, prior).read_bytes() == b"test"
    files.restore(home, artifact, prior)
    assert files.inventory(home) == prior
    assert files.switch(home, artifact, prior) == link.resolve()
    _ = link.resolve().write_bytes(b"damaged")
    files.restore(home, artifact, prior)
    assert files.inventory(home) == prior
    link.unlink(missing_ok=True)
    _ = link.write_bytes(b"foreign")
    with pytest.raises(ValueError, match="unmanaged"):
        files.restore(home, artifact, prior)
    assert link.read_bytes() == b"foreign"


def test_untrusted_policy(tmp_path: Path) -> None:
    path = tmp_path / "policy"
    _ = path.write_text("{}")
    with pytest.raises(ValueError, match="untrusted"):
        _ = site._trusted(path)
    with pytest.raises(ValueError, match="pinned"):
        _ = site.rehearsal.rehearse("workstation", path, "latest")


@pytest.mark.parametrize("fail", [False, True])
def test_site_round_trip(
    tmp_path: Path, artifact: Path, monkeypatch: pytest.MonkeyPatch, fail: bool
) -> None:
    hosts = tuple(release_receipts.profiles())
    state = tmp_path / "controller"
    host = hosts[0]
    policy = JsonObject(
        uid=os.getuid(),
        candidate_receipt=files.fingerprint(bundle.read_manifest(artifact)),
        holds_cleared=True,
        image="test",
        origin="local",
        contracts={"test": "pin"},
        repo=str(tmp_path),
    )

    def trusted(path: Path) -> JsonObject:
        if path.name == "site.json":
            return JsonObject(
                policy,
                host=host,
                baseline=files.fingerprint(files.inventory(tmp_path / "absent")),
            )
        from agent_ops.jsontypes import loads_object

        scope = loads_object((state / "proposals" / "owner.json").read_text())
        assert scope
        return JsonObject(
            approved=release_lifecycle.consent_key(scope),
            owner_record="owner",
            holds_cleared=True,
            expires=time.time() + 120,
            allow_restore=True,
        )

    def driver(target: str, data: JsonObject) -> JsonObject:
        nonlocal host
        host = target
        return release_host.receive(data)

    def checks(_policy: JsonObject, _data: JsonObject, live: Path | None) -> JsonObject:
        if live and fail:
            raise ValueError("live proof failed")
        return JsonObject(checked=True)

    monkeypatch.setattr(site, "_trusted", trusted)
    monkeypatch.setattr(release_site_decision, "trusted", trusted)
    monkeypatch.setattr(release_site_verify, "verify_plans", checks)
    monkeypatch.setattr(release_site_verify, "check_origin", lambda *_: None)
    monkeypatch.setattr(site.rehearsal, "rehearse", lambda *_: JsonObject(smoke="pass"))
    monkeypatch.setattr(site.rehearsal, "smoke", lambda *_: "ok")
    monkeypatch.setattr(site.socket, "gethostname", lambda: host)
    monkeypatch.setattr(
        site.pwd, "getpwuid", lambda _: SimpleNamespace(pw_dir=str(tmp_path / host))
    )
    monkeypatch.setattr(release_host, "_operator", site.operate)
    monkeypatch.setattr(release_host_evidence, "_operator", site.operate)
    monkeypatch.setattr(release_rollout, "request", driver)
    monkeypatch.setattr(release_prepare, "request", driver)

    def deploy() -> None:
        release_rollout.rollout(
            state,
            release_rollout.Request(artifact, ["none"], hosts, "install", "owner"),
            lambda *_: True,
        )

    if fail:
        with pytest.raises(ValueError, match="rolled-back"):
            deploy()
        assert not any((tmp_path / h / files.LAUNCH).is_symlink() for h in hosts)
    else:
        deploy()
        for target in hosts:
            assert files.verify(tmp_path / target, artifact).read_bytes() == b"test"

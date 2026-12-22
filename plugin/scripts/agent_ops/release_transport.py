"""Persistent four-host receiver rooted only in isolated release fixtures."""

from __future__ import annotations

import fcntl
import os
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import release_bundle as bundle
from agent_ops import release_lifecycle as lifecycle
from agent_ops import release_receipts as receipts
from agent_ops.codex_plugin_tree import tree_digest
from agent_ops.jsontypes import JsonObject, loads_object

if TYPE_CHECKING:
    from collections.abc import Generator


from agent_ops.release_transport_identity import artifact_identity as _identity
from agent_ops.release_transport_identity import previous as previous
from agent_ops.release_transport_identity import selected as _selected


def expected(events: list[JsonObject]) -> str:
    newest = sorted(events, key=lambda e: float(str(e["timestamp"])), reverse=True)
    for row in newest:
        if row["step"] == "install" and row["result"] == "pending":
            return str(row["commit"])
    return ""


@dataclass(frozen=True)
class Receiver:
    state: Path
    host: str

    @property
    def root(self) -> Path:
        if self.host not in receipts.profiles() or self.state.name != "fixture":
            raise ValueError("invalid fixture receiver")
        path = self.state / "targets" / self.host
        if path.resolve() != path.absolute() or path == Path.home():
            raise ValueError("fixture root must be private and direct")
        return path

    @contextmanager
    def lock(self) -> Generator[None]:
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        with (self.root / "update.lock").open("ab") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            yield

    def _active(self) -> str:
        link = self.root / "current"
        if not os.path.lexists(link):
            return ""
        identity = str(link.readlink())
        if (
            uuid.UUID(identity).hex != identity
            or link.resolve(strict=True) != self.root / identity
        ):
            raise ValueError("invalid receiver pointer")
        return identity

    def _switch(self, identity: str) -> None:
        link = self.root / "current"
        if not identity:
            link.unlink(missing_ok=True)
            return
        staged = self.root / uuid.uuid4().hex
        staged.symlink_to(identity)
        staged.replace(link)

    def probe(self) -> JsonObject:
        marker = self._active()
        if not marker:
            return JsonObject(absent=True)
        target = self.root / marker
        evidence = loads_object((target / "observation.json").read_text())
        if (
            not evidence
            or evidence["marker"] != marker
            or evidence["host"] != self.host
        ):
            raise ValueError("invalid fixture observation")
        commit = bundle.sha(str(evidence["commit"]))
        provider = target / bundle.PROVIDER / commit
        launcher = target / ".local/bin/agent-ops"
        evidence.update(
            timestamp=time.time(),
            resolution=str(launcher.resolve(strict=True).relative_to(target)),
            contract=bundle.digest(bundle.encode(tree_digest(provider))),
        )
        if launcher.resolve() != provider / "plugin/scripts/agent-ops":
            raise ValueError("launcher does not resolve to release")
        return evidence

    def snapshot(self) -> str:
        observation = self.probe()
        _ = observation.pop("timestamp", None)
        return bundle.digest(bundle.encode([self.host, observation]))

    def rehearse(self, artifact: Path, fixture: JsonObject) -> JsonObject:
        if (
            fixture.get("restored") is not True
            or fixture.get("profile") != receipts.profiles()[self.host]
        ):
            raise ValueError("fixture recovery missing")
        details = _identity(artifact)
        details.update(before=self.snapshot(), fixture=fixture, isolated_host=False)
        return receipts.record(
            self.state,
            receipts.Receipt(self.host, "rehearse", "pass", uuid.uuid4().hex),
            details,
        )

    def _activate(self, artifact: Path, scope: JsonObject) -> None:
        events = receipts.read(self.state, sync=True)
        pending = next(e for e in reversed(events) if e["host"] == self.host)
        if pending["result"] != "pending" or pending["digest"] != scope["digest"]:
            raise ValueError("pending receipt mismatch")
        marker = str(pending["attempt"])
        if uuid.UUID(marker).hex != marker:
            raise ValueError("invalid pending attempt")
        target = self.root / marker
        provider = bundle.copy_bundle(artifact, target)
        evidence = _identity(artifact)
        evidence.update(
            host=self.host,
            marker=marker,
            sequence=int(str(pending["seq"])) + 1,
            activation=marker,
            resolution=str((provider / "plugin/scripts/agent-ops").relative_to(target)),
            live_receipt=f"fixture-{marker}",
        )
        bundle.persist(target / "observation.json", bundle.encode(evidence))
        self._switch(marker)

    def deploy(self, artifact: Path, step: str, plans: list[str]) -> str:
        events = receipts.read(self.state, sync=True)
        scope = _identity(artifact)
        commit = str(scope["commit"])
        rehearsals = JsonObject(
            {host: _selected(events, host, commit) for host in receipts.profiles()}
        )
        inventory = JsonObject(
            {
                host: _selected(events, host, commit)["before"]
                for host in receipts.profiles()
            }
        )
        scope.update(
            rehearsals=rehearsals,
            inventory=inventory,
            recovery="restore prior fixture pointer",
            delivers=plans,
            step=step,
            target=self.host,
        )
        prior = self._active()

        def fixture_authority() -> JsonObject:
            current = receipts.read(self.state, sync=True)
            row = receipts.reconcile(
                self.host, current, commit, self.probe(), time.time()
            )
            if (
                row.get("reason")
                or row["verdict"] in ("pending", "broken")
                or prior != self._active()
            ):
                raise ValueError("unresolved fixture state")
            if step == "rollback":
                _ = previous(current, self.host, commit)
            if any(
                _selected(current, host, commit) != rehearsals[host]
                for host in receipts.profiles()
            ):
                raise ValueError("rehearsal changed")
            return JsonObject(
                approved=lifecycle.consent_key(scope),
                owner_record="fixture-only",
                holds_cleared=True,
            )

        return lifecycle.transaction(
            self.state,
            self.host,
            step,
            scope,
            lifecycle.Operations(
                self.lock(),
                fixture_authority,
                self.snapshot,
                lambda: self._activate(artifact, scope),
                self.probe,
                lambda: self._switch(prior),
            ),
        )


def status(state: Path, names: tuple[str, ...], commit: str) -> JsonObject:
    events = receipts.read(state, sync=True)
    wanted = commit or expected(events)
    rows: list[JsonObject] = []
    for host in names:
        try:
            probe = Receiver(state, host).probe()
        except (OSError, ValueError, KeyError):
            probe = None
        rows.append(receipts.reconcile(host, events, wanted, probe, time.time()))
    current = (
        wanted
        if len(rows) == len(receipts.profiles())
        and all(row["eligible"] for row in rows)
        else None
    )
    return JsonObject(
        hosts=rows,
        current=current,
        transport="fixture",
        expected=wanted,
        ok=all(row["eligible"] for row in rows),
    )

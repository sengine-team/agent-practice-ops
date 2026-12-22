"""Read live host evidence through existing SSH masters, never through fixture roots."""

from __future__ import annotations

import json
import shlex
import socket
import time
import uuid
from contextvars import ContextVar
from typing import TYPE_CHECKING

from agent_ops import release_bundle as bundle
from agent_ops import release_receipts as receipts
from agent_ops import release_transport as transport
from agent_ops.commands import PEER_SSH, make_runner
from agent_ops.jsontypes import JsonObject, loads_object

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

# Do not import the installed package until its entire provider matches the
# controller's manifest. Mismatches retain observed identity for diagnosis.
_PROBE = r"""
import hashlib, json, os, pathlib, shutil, socket, stat, subprocess, sys, time
Path = pathlib.Path
host, commit, digest, tree = sys.argv[1:]
if socket.gethostname() != host:
    sys.exit(1)
row = dict(host=host, timestamp=time.time(), transport="live", checked=False)
def inspect():
    command=shutil.which("agent-ops")
    if not command:
        row["absent"]=True
        return
    home=Path.home()
    launcher=Path(command).resolve(strict=True)
    row["resolution"]=str(launcher)
    base=home/".local/share/agent-practices/host-providers/agent-practice-ops"
    if launcher.parent.parent.parent.parent!=base:
        return
    provider=launcher.parent.parent.parent
    row.update(commit=provider.name,resolution=str(launcher.relative_to(home)))
    if launcher!=provider/"plugin/scripts/agent-ops":
        return
    meta=base/(provider.name+".json")
    if not meta.is_file() or meta.is_symlink():
        return
    manifest=json.loads(meta.read_text())
    row["digest"]=manifest["digest"]
    if not tree or (provider.name, manifest["commit"], manifest["digest"])!=(commit,commit,digest):
        return
    files={}
    for p in sorted(provider.rglob("*")):
        rel=p.relative_to(provider)
        if p.is_symlink():
            return
        if "__pycache__" in rel.parts or p.suffix==".pyc" or p.is_dir():
            continue
        if not p.is_file():
            return
        with p.open("rb") as fd:
            h=hashlib.file_digest(fd,"sha256").hexdigest()
        files[rel.as_posix()]=h+(":x" if p.stat().st_mode&stat.S_IXUSR else ":-")
    raw=(json.dumps(files,sort_keys=True,separators=(",",":"))+"\n").encode()
    if files!=manifest["files"] or hashlib.sha256(raw).hexdigest()!=tree:
        return
    version=json.loads(subprocess.check_output([sys.executable,"-IB",str(launcher),"--version","--json"],timeout=10))
    if (version["commit"],version["digest"])!=(commit,digest) or Path(command).resolve()!=launcher:
        return
    row.update(checked=True,tree=tree)
    path=Path(os.environ.get("XDG_STATE_HOME") or home/".local/state")/"agent-ops/releases/activation.json"
    if not path.is_file() or path.is_symlink():
        return
    marker=json.loads(path.read_text())
    if (marker.get("transport"),marker.get("host"),marker.get("commit"),marker.get("digest"))!=("live",host,commit,digest):
        return
    for key in ("sequence","marker","activation","contract","live_receipt","candidate_receipt"):
        row[key]=marker[key]
inspect()
print(json.dumps(row))
"""


def _pin(store: Path, commit: str) -> tuple[str, str]:
    if not commit:
        return "", ""
    artifact = store / commit / f"release-{commit}.tar.zst"
    try:
        manifest = bundle.read_manifest(artifact)
        digest = bundle.digest(artifact.read_bytes())
        if digest == manifest["digest"] and isinstance(manifest["files"], JsonObject):
            return digest, bundle.digest(bundle.encode(manifest["files"]))
    except (KeyError, OSError, ValueError):
        pass
    return "", ""


# Seconds one host probe may take; dispatch shortens it.
PROBE_SECONDS: ContextVar[float] = ContextVar("release_probe_seconds", default=30)


def observe(host: str, commit: str, digest: str, tree: str) -> JsonObject | None:
    if host not in receipts.profiles():
        raise ValueError("unknown release host")
    args = ["-IB", "-c", _PROBE, host, commit, digest, tree]
    if host == socket.gethostname():
        result = make_runner("python3", seconds=PROBE_SECONDS.get())(args)
    else:
        result = make_runner(PEER_SSH, seconds=PROBE_SECONDS.get())(
            [
                "-o",
                "BatchMode=yes",
                "-o",
                "StrictHostKeyChecking=yes",
                host,
                shlex.join(["python3", *args]),
            ]
        )
    data = loads_object(result.stdout) if result.returncode == 0 else None
    if not data or data.get("host") != host or data.get("transport") != "live":
        return None
    return data


def _trusted(e: JsonObject, host: str, sequence: object) -> bool:
    seen = (e.get("transport"), e.get("host"), e.get("seq"), e.get("result"))
    wanted = ("live", host, sequence, "verified")
    return seen == wanted and e.get("approval") not in (None, "", "fixture-only")


def _row(
    host: str, events: list[JsonObject], commit: str, digest: str, tree: str
) -> JsonObject:
    probe = observe(host, commit, digest, tree)
    row = receipts.reconcile(host, events, commit, probe, time.time())
    if (
        not probe
        or probe.get("absent")
        or row.get("reason")
        or row["verdict"] in ("pending", "broken")
    ):
        return row
    row.update(
        live_commit=probe.get("commit"),
        live_digest=probe.get("digest"),
        resolution=probe.get("resolution"),
        tree_verified=probe.get("checked") is True,
    )
    if not tree or not digest:
        row.update(
            eligible=False,
            verdict="unknown",
            reason="missing or invalid controller bundle",
        )
    elif (
        probe.get("checked") is not True
        or probe.get("tree") != tree
        or probe.get("digest") != digest
        or probe.get("commit") != commit
    ):
        row.update(
            eligible=False, verdict="drifted", reason="installed provider mismatch"
        )
    elif row["eligible"] and not any(
        _trusted(e, host, probe.get("sequence")) for e in events
    ):
        row.update(eligible=False, verdict="unknown", reason="no trusted live receipt")
    return row


def live_rows(
    state: Path,
    store: Path,
    *,
    events: list[JsonObject],
    commit: str,
    names: tuple[str, ...],
) -> Iterator[JsonObject]:
    """Yield each host's verdict against ``commit`` from a live probe."""
    digest, tree = _pin(store, commit)
    for host in names:
        row = _row(host, events, commit, digest, tree)
        latest = receipts.snapshot(state)
        if [r for r in latest if r["host"] == host] != [
            r for r in events if r["host"] == host
        ]:
            row.update(
                eligible=False, verdict="unknown", reason="receipt changed during probe"
            )
        yield row


def report(
    state: Path,
    store: Path,
    action: str,
    *,
    names: tuple[str, ...],
    requested: str,
) -> int:
    events = (
        receipts.snapshot(state)
        if action == "drift"
        else receipts.read(state, sync=True)
    )
    commit = requested or transport.expected(events)
    if commit:
        commit = bundle.sha(commit)
    digest = _pin(store, commit)[0]
    rows: list[JsonObject] = []
    for row in live_rows(state, store, events=events, commit=commit, names=names):
        rows.append(row)
        if action == "verify":
            details = JsonObject(
                commit=commit, digest=digest, transport="live", observation=row
            )
            _ = receipts.record(
                state,
                receipts.Receipt(
                    str(row["host"]),
                    action,
                    "pass" if row["eligible"] else "failed",
                    uuid.uuid4().hex,
                ),
                details,
            )
            if not row["eligible"]:
                break
    return _print_status(rows, commit, action)


def _print_status(rows: list[JsonObject], commit: str, action: str) -> int:
    ok = all(row["eligible"] for row in rows)
    current = commit if ok and len(rows) == len(receipts.profiles()) else None
    print(
        json.dumps(
            {"hosts": rows, "transport": "live", "current": current, "expected": commit}
        )
    )
    return int(action != "status" and not ok)

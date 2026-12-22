"""Release transport identity."""

from __future__ import annotations

from pathlib import Path

from agent_ops import release_bundle as bundle
from agent_ops.jsontypes import JsonObject


def artifact_identity(artifact: Path) -> JsonObject:
    manifest = bundle.read_manifest(artifact)
    if bundle.digest(artifact.read_bytes()) != manifest["digest"]:
        raise ValueError("bundle digest mismatch")
    files = manifest["files"]
    if not isinstance(files, JsonObject) or not files.get("plugin/scripts/agent-ops"):
        raise ValueError("incomplete provider manifest")
    return JsonObject(
        commit=manifest["commit"],
        digest=manifest["digest"],
        contract=bundle.digest(bundle.encode(files)),
        candidate_receipt=bundle.digest(bundle.encode(manifest)),
        installer=bundle.digest(Path(bundle.__file__).read_bytes()),
        transport="fixture",
    )


def selected(events: list[JsonObject], host: str, commit: str) -> JsonObject:
    for row in reversed(events):
        if (
            row["host"] == host
            and row["step"] == "rehearse"
            and row.get("commit") == commit
        ):
            if row["result"] == "pass" and row.get("transport") == "fixture":
                return row
            break
    raise ValueError(f"missing rehearsal for {host}")


def previous(events: list[JsonObject], host: str, requested: str) -> str:
    current = ""
    for row in reversed(events):
        if (
            row["host"] != host
            or row["step"] not in ("install", "rollback")
            or row["result"] != "verified"
        ):
            continue
        commit = bundle.sha(str(row["commit"]))
        if not current:
            current = commit
        elif commit != current and (not requested or commit == requested):
            return commit
    raise ValueError("rollback needs a previously verified fixture release")

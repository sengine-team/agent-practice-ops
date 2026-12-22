"""Release fleet cli."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import release_bundle as bundle
from agent_ops import release_receipts as receipts
from agent_ops import release_transport as transport
from agent_ops.jsontypes import JsonObject

if TYPE_CHECKING:
    import argparse


def _host_option(sub: argparse.ArgumentParser, action: str) -> None:
    if action == "rollout":
        sub.set_defaults(release_host="all")
    elif action != "status":
        choices = list(receipts.profiles())
        if action != "rollback":
            choices.append("all")
        _ = sub.add_argument(
            "--host",
            dest="release_host",
            required=action != "drift",
            choices=choices,
            default="all",
        )


def register(parser: argparse.ArgumentParser) -> None:
    actions = parser.add_subparsers(dest="release_action")
    _ = actions.add_parser("build").add_argument(
        "--commit", dest="release_commit", required=True
    )
    for action in (
        "rehearse",
        "install",
        "rollout",
        "verify",
        "rollback",
        "drift",
        "status",
    ):
        sub = actions.add_parser(action)
        if action in ("rollout", "rollback"):
            _ = sub.add_argument(
                "--approval-id",
                dest="release_approval",
                default="",
                help="Reference to the existing owner decision on each host",
            )
        _host_option(sub, action)
        if action in ("rehearse", "install", "rollout", "verify"):
            _ = sub.add_argument("--release", dest="release_id", required=True)
        _ = sub.add_argument(
            "--offline",
            action="store_true",
            dest="release_offline",
            help="Use the isolated four-host fixture only. Produces no live proof.",
        )
        if action in ("install", "rollout"):
            _ = sub.add_argument(
                "--delivers", dest="release_plans", action="append", required=True
            )
        if action == "rollback":
            _ = sub.add_argument("--to", dest="release_to")
        if action in ("status", "drift"):
            _ = sub.add_argument("--json", action="store_true")


def _seed(root: Path, profile: str) -> Path | None:
    """Represent the four known layout cases, without claiming a host inventory."""
    launcher = root / ".local/bin/agent-ops"
    launcher.parent.mkdir(parents=True)
    if profile == "inventory-first":
        return None
    if profile == "legacy-copy":
        previous = root / ".local/share/laptop-interface/agent-ops/agent-ops"
    else:
        previous = root / bundle.PROVIDER / ("0" * 40) / "plugin/scripts/agent-ops"
        units = root / ".config/systemd/user"
        units.mkdir(parents=True)
        _ = (units / "agent-ops-tick.timer").write_text("fixture")
        if profile == "full-providers":
            hooks = root / ".config/agent-ops"
            hooks.mkdir()
            _ = (hooks / "hooks.json").write_text("{}")
    previous.parent.mkdir(parents=True)
    _ = previous.write_text("retained fixture")
    launcher.symlink_to(previous)
    return previous


def _exercise(root: Path, host: str, launcher: Path) -> JsonObject:
    profile = receipts.profiles()[host]
    previous = _seed(root, profile)
    link = root / ".local/bin/agent-ops"
    before = link.readlink() if previous else None
    staged = link.with_name("agent-ops.candidate")
    staged.symlink_to(launcher.resolve(strict=True))
    staged.replace(link)
    try:
        if not link.samefile(launcher):
            raise ValueError("offline switch failed")
    finally:
        if before is not None:
            staged.symlink_to(before)
            staged.replace(link)
        else:
            link.unlink()
    if (previous is None and os.path.lexists(link)) or (
        previous is not None
        and (link.readlink() != previous or link.read_text() != "retained fixture")
    ):
        raise ValueError("offline recovery failed")
    return JsonObject(
        profile=profile,
        prior="absent" if previous is None else str(previous.relative_to(root)),
        restored=True,
    )


def stage(artifact: Path, manifest: JsonObject, host: str) -> JsonObject:
    """Exercise only the copied installer layout, without invoking payload programs."""
    installer = Path(__file__).resolve().parents[3] / "scripts/install.bash"
    with tempfile.TemporaryDirectory() as work:
        root = Path(work).resolve() / "home"
        if installer.is_file():
            _ = subprocess.run(
                [
                    "bash",
                    str(installer),
                    "--bundle",
                    str(artifact),
                    "--root",
                    str(root),
                ],
                check=True,
                stdout=subprocess.PIPE,
            )
        else:
            _ = bundle.copy_bundle(artifact, root)
        provider = root / bundle.PROVIDER / str(manifest["commit"])
        launcher = root / ".local/bin/agent-ops"
        if launcher.resolve(strict=True) != provider / "plugin/scripts/agent-ops":
            raise ValueError("wrong launcher resolution")
        return _exercise(root.parent / "profile", host, launcher)


def offline_rollout(
    state: Path, artifact: Path, names: tuple[str, ...], plans: list[str]
) -> int:
    manifest = bundle.read_manifest(artifact)
    commit = str(manifest["commit"])
    for host in names:
        receiver = transport.Receiver(state, host)
        with receiver.lock():
            _ = receiver.rehearse(artifact, stage(artifact, manifest, host))
    for host in names:
        outcome = transport.Receiver(state, host).deploy(artifact, "install", plans)
        if outcome != "verified" or not transport.status(state, (host,), commit)["ok"]:
            print(json.dumps({"host": host, "result": outcome, "transport": "fixture"}))
            return 1
    report = transport.status(state, names, commit)
    print(json.dumps(report))
    return int(report["current"] != commit)


def release_store() -> Path:
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share") / (
        "agent-practices/releases"
    )

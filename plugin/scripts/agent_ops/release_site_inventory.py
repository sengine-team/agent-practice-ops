"""Release site inventory."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

from agent_ops import release_bundle as bundle
from agent_ops.codex_plugin_tree import tree_digest
from agent_ops.jsontypes import JsonObject

LAUNCH = Path(".local/bin/agent-ops")

ENTRY = Path("plugin/scripts/agent-ops")


def fingerprint(value: object) -> str:
    return bundle.digest(bundle.encode(value))


def _launcher(home: Path, link: Path) -> JsonObject:
    if any(p.resolve() != p for p in (link.parent, home / bundle.PROVIDER)):
        raise ValueError("redirected release directory")
    if os.path.lexists(link) and not link.is_symlink():
        raise ValueError("unmanaged launcher")
    row = JsonObject(target=None)
    if link.is_symlink():
        resolved = link.resolve(strict=True)
        if not resolved.is_relative_to(home) or not resolved.is_file():
            raise ValueError("invalid prior launcher")
        row.update(
            target=str(link.readlink()), executable=bundle.digest(resolved.read_bytes())
        )
        if resolved.is_relative_to(home / bundle.PROVIDER):
            provider = resolved.parents[2]
            if (
                provider.parent != home / bundle.PROVIDER
                or resolved != provider / ENTRY
            ):
                raise ValueError("unexpected provider layout")
            row["provider"] = fingerprint(tree_digest(provider))
    return row


def inventory(home: Path) -> JsonObject:
    link = home / LAUNCH
    row = _launcher(home, link)
    legacy = home / ".local/share/laptop-interface/agent-ops"
    row["legacy"] = fingerprint(tree_digest(legacy))
    row["settings"] = JsonObject(
        {
            name: bundle.digest((home / name).read_bytes())
            if (home / name).is_file()
            else None
            for name in (
                ".claude/settings.json",
                ".codex/config.toml",
                ".config/agent-ops/config.toml",
                ".profile",
                ".bash_profile",
                ".zprofile",
            )
        }
    )
    units = home / ".config/systemd/user"
    row["units"] = JsonObject(
        {
            str(p.relative_to(units)): [
                str(p.resolve(strict=True)),
                bundle.digest(p.read_bytes()),
            ]
            for p in units.rglob("agent-ops*")
            if p.is_symlink() or p.is_file()
        }
    )
    if row["units"]:
        runtime = f"/run/user/{os.getuid()}"
        env = {
            "PATH": "/usr/bin:/bin",
            "HOME": str(home),
            "XDG_RUNTIME_DIR": runtime,
            "DBUS_SESSION_BUS_ADDRESS": f"unix:path={runtime}/bus",
        }

        def query(*args: str) -> str:
            return subprocess.check_output(
                ["systemctl", "--user", *args], env=env, text=True, timeout=10
            )

        row["services"] = query(
            "show",
            "agent-ops-*.service",
            "agent-ops-*.timer",
            "--property=Id,UnitFileState,ActiveState,SubState",
        )
        for service in units.glob("agent-ops-*.service"):
            if not any(
                line.startswith("ExecStart=")
                and (str(link) in line or "%h/.local/bin/agent-ops" in line)
                for line in service.read_text().splitlines()
            ):
                raise ValueError("service bypasses release launcher")
    return row

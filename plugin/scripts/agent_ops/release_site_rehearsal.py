"""Exercise a pinned target profile in a disposable, disconnected systemd container."""

from __future__ import annotations

import re
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path

from agent_ops import release_bundle as bundle
from agent_ops import release_site_files as files
from agent_ops.jsontypes import JsonObject, loads_object
from agent_ops.release_receipts import profiles


def smoke(launcher: Path, manifest: JsonObject) -> str:
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp)
        repo = home / "repo"
        repo.mkdir()
        config = home / ".config/agent-ops"
        config.mkdir(parents=True)
        _ = (config / "config.toml").write_text('[divisions.probe]\nshort = "probe"\n')
        env = {
            "HOME": tmp,
            "PATH": "/usr/bin:/bin",
            "XDG_RUNTIME_DIR": tmp,
            "TMPDIR": tmp,
            "CODEX_HOME": str(home / ".codex"),
            "CLAUDE_CONFIG_DIR": str(home / ".claude"),
        }
        _ = subprocess.run(
            ["git", "init", "-q", "-b", "master"], cwd=repo, env=env, check=True
        )

        def cli(*args: str) -> str:
            return subprocess.check_output(
                [sys.executable, "-IB", str(launcher), *args],
                env=env,
                cwd=repo,
                text=True,
                timeout=30,
            )

        version = loads_object(cli("--version", "--json"))
        if not version or any(
            version.get(k) != manifest[k] for k in ("commit", "digest")
        ):
            raise ValueError("installed version mismatch")
        token = uuid.uuid4().hex
        _ = cli(
            "brief",
            "add",
            "--division",
            "probe",
            "--title",
            token,
            "--summary",
            "scratch worker completed",
            "--severity",
            "info",
        )
        inbox = cli("brief", "list", "--division", "probe", "--all", "--json")
        if token not in inbox:
            raise ValueError("worker brief missing")
        return bundle.digest(inbox.encode())


def _namespaces() -> JsonObject:
    return JsonObject(
        {
            key: str(Path(f"/proc/self/ns/{key}").readlink())
            for key in ("pid", "mnt", "net")
        }
    )


def exercise(host: str, profile: str, artifact: Path) -> None:
    """Inside a preseeded, host-matched image only."""
    home = Path("/root")
    if (
        not Path("/run/.containerenv").exists()
        or Path("/proc/1/comm").read_text().strip() != "systemd"
    ):
        raise ValueError("missing disposable systemd runtime")
    if Path("/etc/agent-ops-profile").read_text().strip() != profile:
        raise ValueError("wrong rehearsal fixture")
    _ = subprocess.run(["systemctl", "start", "user@0.service"], check=True)
    prior = files.inventory(home)
    if (
        profile == "legacy-copy"
        and not (home / ".local/share/laptop-interface/agent-ops/agent-ops").is_file()
    ):
        raise ValueError("legacy fixture missing")
    if profile in (
        "snapshot-without-bundle",
        "full-providers",
    ) and not prior.get("provider"):
        raise ValueError("missing snapshot fixture")
    if profile == "full-providers" and (
        not prior["units"] or not (home / ".codex/config.toml").is_file()
    ):
        raise ValueError("missing hook or unit fixture")
    env = {
        "PATH": "/usr/bin:/bin",
        "HOME": "/root",
        "XDG_RUNTIME_DIR": "/run/user/0",
        "DBUS_SESSION_BUS_ADDRESS": "unix:path=/run/user/0/bus",
    }
    _ = subprocess.check_output(["systemctl", "--user", "list-units"], env=env)
    launcher = files.switch(home, artifact, prior)
    receipt = smoke(launcher, bundle.read_manifest(artifact))
    files.restore(home, artifact, prior)
    print(
        bundle.encode(
            JsonObject(
                host=host,
                smoke=receipt,
                namespaces=_namespaces(),
                python=sys.version,
                os_release=bundle.digest(Path("/etc/os-release").read_bytes()),
                prior=files.fingerprint(prior),
            )
        ).decode(),
        end="",
    )


def rehearse(host: str, artifact: Path, image: str) -> JsonObject:
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", image):
        raise ValueError("rehearsal needs a pinned local image")
    name = "agent-ops-check-" + uuid.uuid4().hex
    runtime = Path(__file__).resolve().parents[1]
    podman = ["/usr/bin/podman"]
    with tempfile.TemporaryDirectory() as tmp:
        for source in (artifact, artifact.with_name("manifest.json")):
            bundle.persist(Path(tmp) / source.name, source.read_bytes())
        _ = subprocess.check_output(
            [
                *podman,
                "run",
                "--detach",
                "--rm",
                "--pull=never",
                "--name",
                name,
                "--network=none",
                "--pid=private",
                "--ipc=private",
                "--systemd=always",
                "--volume",
                f"{tmp}:/input:ro",
                "--volume",
                f"{runtime}:/runtime:ro",
                "--entrypoint",
                "/sbin/init",
                image,
            ],
            timeout=45,
        )
        try:
            raw = subprocess.check_output(
                [
                    *podman,
                    "exec",
                    "--user",
                    "0",
                    name,
                    "/usr/bin/env",
                    "-i",
                    "PATH=/usr/bin:/bin",
                    "HOME=/root",
                    "/usr/bin/python3",
                    "-IB",
                    "-c",
                    "import sys;sys.path.insert(0,'/runtime');from pathlib import Path;from agent_ops.release_site_rehearsal import exercise;exercise(sys.argv[1],sys.argv[2],Path(sys.argv[3]))",
                    host,
                    profiles()[host],
                    "/input/" + artifact.name,
                ],
                timeout=180,
            )
        finally:
            _ = subprocess.run(
                [*podman, "rm", "--force", "--ignore", name], check=True, timeout=30
            )
    result = loads_object(raw.decode())
    if (
        not result
        or result.get("host") != host
        or not result.get("smoke")
        or result.get("python") != sys.version
        or result.get("os_release")
        != bundle.digest(Path("/etc/os-release").read_bytes())
    ):
        raise ValueError("invalid rehearsal result")
    ns = result.get("namespaces")
    if not isinstance(ns, JsonObject) or any(
        not ns.get(k) or ns[k] == v for k, v in _namespaces().items()
    ):
        raise ValueError("missing rehearsal isolation")
    return result

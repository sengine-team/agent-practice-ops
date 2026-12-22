"""Compare collector off/on for the pinned Claude worker route in a disposable namespace."""

from __future__ import annotations

import argparse
import compileall
import fcntl
import hashlib
import json
import math
import os
import pathlib
import shutil
import socket
import statistics
import subprocess
import sys
import tempfile
import time

Path = pathlib.Path
ROOT = Path(__file__).resolve().parent.parent
FIXTURE = ROOT / "tests/fixtures/ops_telemetry/manifest.json"


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def isolated() -> bool:
    """Some runners already prohibit even socket creation."""
    for family in (socket.AF_INET, socket.AF_INET6):
        try:
            with socket.socket(family):
                return False
        except PermissionError:
            continue
    return True


def check(ok: bool, message: str) -> None:
    if not ok:
        raise ValueError(message)


def inside() -> None:
    import resource

    root = Path("/s/agent-ops")
    raw = root / "telemetry/ops.jsonl"
    config = root / "config.toml"
    config.write_text('mode = "enforce"\n')
    fixture = json.loads(Path("/manifest").read_bytes())
    check(
        isolated() or len(Path("/proc/net/dev").read_text().splitlines()) == 3,
        "Network available",
    )
    check(os.statvfs("/plugin").f_flag & os.ST_RDONLY != 0, "Writable artifact")
    check(not Path("/home").exists() and shutil.which("herdr") is None, "Host visible")
    os.umask(0o077)
    with (raw.parent / "writer.lock").open("xb") as lock:
        raw.touch()
        for line in sys.stdin:
            enabled, idx, mode = json.loads(line)
            case = fixture["cases"][idx]
            raw.chmod(0o600)
            with raw.open("wb") as target:
                if mode == "full":
                    target.truncate(16 * 1024**2)
            if mode == "unwritable":
                raw.chmod(0o400)
            if mode == "contended":
                fcntl.flock(lock, fcntl.LOCK_EX)
            command = case["input"]
            payload = (
                "{"
                if command == "{"
                else json.dumps(
                    {
                        "tool_name": "Bash",
                        "tool_input": {"command": command},
                        "cwd": "/s",
                        "session_id": fixture["seed"],
                        "hook_event_name": fixture["event"],
                    }
                )
            )
            env = dict(os.environ, AGENT_OPS_TELEMETRY=str(enabled))
            cpu = resource.getrusage(resource.RUSAGE_CHILDREN)
            start = time.monotonic_ns()
            proc = subprocess.run(
                fixture["argv"],
                input=payload.encode(),
                env=env,
                capture_output=True,
                timeout=5,
                check=False,
            )
            elapsed = time.monotonic_ns() - start
            after = resource.getrusage(resource.RUSAGE_CHILDREN)
            used = after.ru_utime + after.ru_stime - cpu.ru_utime - cpu.ru_stime
            fcntl.flock(lock, fcntl.LOCK_UN)
            check(
                proc.returncode == fixture["exit"]
                and proc.stdout == case["stdout"].encode()
                and proc.stderr == case.get("stderr", fixture["stderr"]).encode(),
                "Hook response changed: " + case["id"],
            )
            expected = enabled and mode == "normal"
            if expected:
                frame = raw.read_bytes()
                row = json.loads(frame)
                check(
                    (
                        row["kind"],
                        row["op"],
                        row["source"],
                        row["status"],
                        row["exit_code"],
                    )
                    == (
                        "hook",
                        fixture["event"],
                        fixture["adapter"],
                        case["status"],
                        proc.returncode,
                    ),
                    "Wrong sample",
                )
                check(
                    b"fixture" not in frame and b"synthetic" not in frame,
                    "Payload leaked",
                )
            else:
                check(
                    raw.stat().st_size == (16 * 1024**2 if mode == "full" else 0),
                    "Unexpected sample",
                )
            state = {}
            for entry in root.iterdir():
                if entry in (raw.parent, config):
                    continue
                check(entry.name in fixture["writes"], "Unexpected effect")
                for file in sorted(entry.rglob("*")) if entry.is_dir() else [entry]:
                    if file.is_file():
                        state[str(file.relative_to(root))] = [
                            json.loads(s) for s in file.read_bytes().splitlines()
                        ]
                if entry.is_dir():
                    shutil.rmtree(entry)
                else:
                    entry.unlink()
            print(
                json.dumps(
                    [
                        elapsed,
                        round(used * 1e9),
                        digest(json.dumps(state, sort_keys=True).encode()),
                    ]
                ),
                flush=True,
            )


def sandbox(plugin: Path, fixture: Path) -> list[str]:
    args = [
        "bwrap",
        "--unshare-user",
        "--unshare-uts",
        "--unshare-pid",
        "--unshare-ipc",
        "--new-session",
        "--die-with-parent",
        "--clearenv",
    ]
    if not isolated():
        args.append("--unshare-net")
    for src, dst in [
        (plugin, "/plugin"),
        (fixture, "/manifest"),
        (Path(__file__), "/probe"),
        (Path(sys.base_prefix), "/py"),
        (Path("/usr/lib"), "/usr/lib"),
    ]:
        args.extend(["--ro-bind", str(src), dst])
    for name, value in {
        "HOME": "/s",
        "PATH": "/py/bin",
        "XDG_STATE_HOME": "/s",
        "XDG_CONFIG_HOME": "/s",
        "AGENT_OPS_DISPATCH_ID": "fixture",
        "AGENT_OPS_MODE": "investigate",
        "AGENT_OPS_DIVISION": "fixture",
        "AGENT_RUNS_HOOK_HOST": "claude",
        "AGENT_RUNS_NO_TICK": "1",
        "LC_ALL": "C",
        "CLAUDE_PLUGIN_ROOT": "/plugin",
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONPATH": "/clock",
    }.items():
        args.extend(["--setenv", name, value])
    return [
        *args,
        "--ro-bind",
        str(plugin.parent / "clock"),
        "/clock",
        "--symlink",
        "usr/lib",
        "/lib64",
        "--symlink",
        "usr/lib",
        "/lib",
        "--proc",
        "/proc",
        "--dev",
        "/dev",
        "--tmpfs",
        "/s",
        "--size",
        "67108864",
        "--perms",
        "0700",
        "--tmpfs",
        "/s/agent-ops/telemetry",
        "--chdir",
        "/s",
        "/py/bin/python3",
        "-B",
        "/probe",
    ]


def run(args: argparse.Namespace) -> None:
    out = Path(args.output)
    check(
        not any(out.iterdir()) and out.stat().st_mode & 0o077 == 0,
        "Need an empty private directory",
    )
    fixture = Path(args.fixtures).resolve()
    check(fixture.read_bytes() == FIXTURE.read_bytes(), "Manifest changed")
    manifest = json.loads(fixture.read_bytes())
    rev = subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True
    ).strip()
    check(
        args.base == args.candidate == rev and args.pairs > 0,
        "Pilot requires identical HEAD revisions and positive pairs",
    )
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        archive = subprocess.check_output(["git", "archive", rev, "plugin"], cwd=ROOT)
        subprocess.run(["tar", "-xf", "-", "-C", tmp], input=archive, check=True)
        plugin = work / "plugin"
        check(
            compileall.compile_dir(plugin / "scripts", quiet=2, ddir="/plugin/scripts"),
            "Artifact compilation failed",
        )
        route = json.loads((plugin / "hooks/hooks.json").read_bytes())["hooks"][
            "PreToolUse"
        ]
        check(
            route[0]["hooks"][0]["command"] == manifest["command"],
            "Native route changed",
        )
        clock = work / "clock"
        clock.mkdir()
        (clock / "sitecustomize.py").write_text(
            "import time\ntime.time=lambda:1800000000.0\n"
        )
        requests = []
        ids = []
        for i in range(args.pairs):
            for mode in manifest["conditions"]:
                for idx, case in enumerate(manifest["cases"]):
                    ids.append((mode, case["id"], i % 2))
                    requests.extend(
                        json.dumps([b, idx, mode]) for b in (i % 2, 1 - i % 2)
                    )
        results = subprocess.run(
            sandbox(plugin, fixture),
            input="\n".join(requests) + "\n",
            text=True,
            stdout=subprocess.PIPE,
            check=True,
            timeout=len(requests) * 6,
        )
        lines = results.stdout.splitlines()
        check(len(lines) == len(requests), "Incomplete captures")
        pairs = []
        for i, (mode, case, first) in enumerate(ids):
            off = json.loads(lines[2 * i + first])
            on = json.loads(lines[2 * i + 1 - first])
            check(off[2] == on[2], "State mismatch: " + case)
            pairs.append([mode, case, off[:2], on[:2]])
        receipt = {
            "scope": "Claude PreToolUse hook only. No tick or rollout proof.",
            "interpreter": digest(Path(sys.executable).read_bytes()),
            "revision": rev,
            "pairs": args.pairs,
            "samples": pairs,
            "artifact": digest(archive),
            "fixture": digest(fixture.read_bytes()),
            "python": sys.version,
            "runner": digest(Path(__file__).read_bytes()),
        }
        with (out / "hook.json").open("x") as f:
            os.fchmod(f.fileno(), 0o600)
            json.dump(receipt, f)


def verify(folder: Path) -> None:
    receipt = json.loads((folder / "hook.json").read_bytes())
    manifest = json.loads(FIXTURE.read_bytes())
    check(
        receipt["fixture"] == digest(FIXTURE.read_bytes())
        and receipt["runner"] == digest(Path(__file__).read_bytes()),
        "Changed fixture or runner",
    )
    data = receipt["samples"]
    count = receipt["pairs"]
    check(
        count > 0
        and len(data) == count * len(manifest["conditions"]) * len(manifest["cases"]),
        "Incomplete pairs",
    )
    failures = []
    for condition in manifest["conditions"]:
        for case in manifest["cases"]:
            deltas = sorted(
                (on[0] - off[0]) / 1e6
                for mode, name, off, on in data
                if (mode, name) == (condition, case["id"])
            )
            check(len(deltas) == count, "Missing samples")
            mid = statistics.median(deltas)
            high = deltas[math.ceil(count * 0.95) - 1]
            print(condition, case["id"], count, f"p50={mid:.3f}ms p95={high:.3f}ms")
            if condition == "normal" and max(mid, high) >= 1:
                failures.append(case["id"])
    check(count >= 100, "Insufficient pairs")
    check(not failures, f"Normal overhead exceeded for {failures}")


if __name__ == "__main__":
    if Path(__file__) == Path("/probe"):
        inside()
    else:
        parser = argparse.ArgumentParser(description=__doc__)
        parser.add_argument("action", choices=["run", "verify"])
        parser.add_argument("--case", choices=["t"], required=True)
        parser.add_argument("--profile", choices=["pilot"], default="pilot")
        parser.add_argument("--order", choices=["alternate"], default="alternate")
        parser.add_argument("--fixtures", default=FIXTURE)
        parser.add_argument("--pairs", type=int, default=100)
        for key in ("base", "candidate", "output", "receipt"):
            parser.add_argument("--" + key)
        opts = parser.parse_args()
        if opts.action == "run":
            run(opts)
        else:
            verify(Path(opts.receipt))

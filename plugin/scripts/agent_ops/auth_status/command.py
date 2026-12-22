"""``agent-ops auth status [--json] [--host NAME] [--warn]``."""

from __future__ import annotations

import json
import sys
from datetime import datetime
from typing import TYPE_CHECKING

from agent_ops import notify, offload
from agent_ops.auth_status import matrix, signin, warn
from agent_ops.auth_status.model import ALARM_STATES, PROVIDERS
from agent_ops.commands import make_runner

if TYPE_CHECKING:
    import argparse
    from collections.abc import Callable, Sequence

    from agent_ops.auth_status.matrix import HostAuth


def configure_parser(cmd: argparse.ArgumentParser) -> None:
    """Add the ``auth status`` subcommand."""
    sub = cmd.add_subparsers(dest="auth_command", required=True)
    status = sub.add_parser("status", help="read-only sign-in state per host and agent")
    _ = status.add_argument("--json", dest="json_out", action="store_true")
    _ = status.add_argument("--host", default="", help="one host, or 'local'")
    _ = status.add_argument(
        "--warn", action="store_true", help="send the daily sign-in warnings"
    )
    login = sub.add_parser("signin", help="open one login tab per needed sign-in")
    _ = login.add_argument(
        "--host", default="", help="one host; default: every host needing sign-in"
    )
    _ = login.add_argument(
        "--provider", action="append", choices=PROVIDERS, dest="providers"
    )


def as_json(rows: Sequence[HostAuth]) -> str:
    """The matrix as JSON: states, evidence labels and expiries only."""
    hosts = [
        {
            "host": row.host,
            "note": row.note,
            "providers": [
                {
                    "provider": c.provider,
                    "state": c.state.value,
                    "evidence": c.evidence,
                    "expires_at": c.expires_at.isoformat() if c.expires_at else None,
                }
                for c in row.providers
            ],
        }
        for row in rows
    ]
    return json.dumps({"hosts": hosts}, indent=2)


def as_text(rows: Sequence[HostAuth]) -> str:
    """One line per host: each provider's state and evidence."""
    lines: list[str] = []
    for row in rows:
        cells = "  ".join(
            f"{c.provider}={c.state.value} [{c.evidence}]" for c in row.providers
        )
        note = f"  ({row.note})" if row.note else ""
        lines.append(f"{row.host}: {cells}{note}")
    return "\n".join(lines)


def send_line(line: str) -> bool:
    """Send an alarm with a Sign in now button, and any other line plainly."""
    target = warn.signin_target(line)
    if target is None:
        return notify.send_line(line)
    done = make_runner("systemd-run")(signin.offer_args(line, *target)[1:])
    return done.returncode == 0


def send_warnings(
    rows: Sequence[HostAuth],
    now: datetime,
    send: Callable[[str], bool] = send_line,
) -> list[str]:
    """Send today's warnings and save what was sent."""
    path = warn.state_file()
    memory = warn.load(path)
    lines = warn.plan(rows, memory, now)
    for line in lines:
        _ = send(line)
    warn.save(path, memory)
    return lines


def needs_signin(
    rows: Sequence[HostAuth], only: Sequence[str] | None = None
) -> dict[str, list[str]]:
    """Providers per host that need sign-in or expire soon."""
    needs: dict[str, list[str]] = {}
    for row in rows:
        for cell in row.providers:
            if cell.state in ALARM_STATES and (not only or cell.provider in only):
                needs.setdefault(row.host, []).append(cell.provider)
    return needs


def _open(needs: dict[str, list[str]]) -> int:
    """Open the login tabs, reaching each host by its configured SSH name."""
    targets = {h.name: h.ssh_host for h in offload.load_hosts() if not h.local}
    herdr = make_runner("herdr")

    def to_top(ws: str) -> None:
        error = signin.move_to_top(ws, herdr)
        if error:
            _ = sys.stderr.write(f"could not move {ws} to the top: {error}\n")

    done = signin.open_logins(needs, targets, herdr, to_top)
    lines = [f"{p} on {h}" for h, ps in needs.items() for p in ps]
    _ = sys.stdout.write(
        f"opened login tabs in {signin.URGENT_WORKSPACE}: " + ", ".join(lines) + "\n"
    )
    return done


def _signin(host: str, providers: list[str] | None) -> int:
    if host and providers:
        return _open({host: providers})
    rows = matrix.build(datetime.now().astimezone(), host)
    needs = needs_signin(rows, providers)
    if not needs:
        _ = sys.stdout.write("every agent is signed in; nothing to do\n")
        return 0
    return _open(needs)


def cmd_args(args: argparse.Namespace) -> int:
    """Run ``auth status`` or ``auth signin``."""
    if args.auth_command == "signin":
        return _signin(str(args.host), args.providers)
    now = datetime.now().astimezone()
    host: str = args.host
    rows = matrix.build(now, host)
    if host and not rows:
        _ = sys.stderr.write(f"agent-ops auth status: no host named {host!r}\n")
        return 2
    if args.warn:
        for line in send_warnings(rows, now):
            _ = sys.stdout.write(line + "\n")
        return 0
    _ = sys.stdout.write((as_json(rows) if args.json_out else as_text(rows)) + "\n")
    return 0

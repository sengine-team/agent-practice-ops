"""Exercise timer activation without access to a user manager."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).parents[2]


def _schedule_desk_sleep(home: Path, value: str = "true") -> None:
    config = home / ".config/agent-ops/config.toml"
    config.parent.mkdir(parents=True)
    _ = config.write_text(f"[desks]\nsleep_timer = {value}\n", encoding="utf-8")


# The installer needs a python3 with tomllib. Apple's /usr/bin/python3 is 3.9.
_PYTHON3 = f'#!/bin/bash\nexec "{sys.executable}" "$@"\n'


@pytest.mark.parametrize("action", ["enable", "disable", "automatic", "failed"])
def test_timer_control(tmp_path: Path, action: str) -> None:
    tools = tmp_path / ".local/bin"
    tools.mkdir(parents=True)
    root = (
        tmp_path
        / ".local/share/agent-practices/host-providers/agent-practice-ops"
        / ("a" * 40)
    )
    entry = root / "plugin/scripts/agent-ops"
    entry.parent.mkdir(parents=True)
    entry.touch(mode=0o755)
    (tools / "agent-ops").symlink_to(entry)
    units = root / "plugin/systemd"
    units.mkdir()
    for ext in ("timer", "service"):
        source = _ROOT / "plugin/systemd" / f"agent-ops-desk-sleep.{ext}"
        _ = (units / source.name).write_bytes(source.read_bytes())
    script = """#!/bin/bash
set -eu
echo "$*" >>"$HOME/calls"
case $2 in
  is-enabled) echo "$EXPECTED";;
  is-active) echo "$ACTIVE";;
  show) echo "$HOME/.config/systemd/user/$3";;
esac
"""
    for name, body in (
        ("python3", _PYTHON3),
        ("systemctl", script),
        ("getent", '#!/bin/bash\necho "user:x:1:1::${HOME}:/bin/bash"'),
    ):
        tool = tools / name
        _ = tool.write_text(body)
        tool.chmod(0o755)
    _schedule_desk_sleep(tmp_path)
    env = {
        "HOME": str(tmp_path),
        "PATH": f"{tools}:{os.defpath}",
        "EXPECTED": "disabled" if action == "disable" else "enabled",
        "ACTIVE": "inactive" if action in {"failed", "disable"} else "active",
    }
    arg = (
        "--desk-sleep-timer"
        if action == "automatic"
        else "--disable-desk-sleep"
        if action == "disable"
        else "--enable-desk-sleep"
    )
    result = subprocess.run(
        ["bash", str(_ROOT / "scripts/install.bash"), arg],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert (result.returncode == 0) == (action != "failed"), result.stderr
    expected = "disable" if action == "disable" else "enable"
    assert (
        f"--user {expected} --now agent-ops-desk-sleep.timer"
        in (tmp_path / "calls").read_text()
    )


@pytest.mark.parametrize(
    ("flags", "expected", "configured"),
    [
        (["--cli-only"], "", "true"),
        (["--cli-only", "--desk-sleep-timer"], "enable", "true"),
        (["--enable-desk-sleep", "--cli-only"], "enable", "true"),
        (["--cli-only", "--disable-desk-sleep"], "disable", "true"),
        (["--host", "none"], "enable", "true"),
        (["--host", "none"], "", "false"),
    ],
)
def test_desktop_timer_defaults(
    tmp_path: Path, flags: list[str], expected: str, configured: str
) -> None:
    _schedule_desk_sleep(tmp_path, configured)
    for name, body in (
        ("python3", _PYTHON3.partition("\n")[2]),
        ("getent", 'echo "user:x:1:1::${HOME}:/bin/bash"'),
        ("systemctl", "exit 1"),
    ):
        tool = tmp_path / name
        _ = tool.write_text(f"#!/bin/bash\n{body}\n")
        tool.chmod(0o755)
    result = subprocess.run(
        ["bash", str(_ROOT / "scripts/install.bash"), "--dry-run", *flags],
        env={"HOME": str(tmp_path), "PATH": f"{tmp_path}:{os.defpath}"},
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    if expected:
        assert f"Would {expected}-desk-sleep and verify" in result.stdout
    else:
        assert "desk-sleep" not in result.stdout
        assert "desk sleep" not in result.stdout

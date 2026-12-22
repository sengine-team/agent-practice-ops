"""Weekly full Sprawl scan timer timeout split and copy-not-symlink installer tests."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).parents[2]
SERVICE_UNIT = REPO_ROOT / "plugin" / "systemd" / "agent-sprawl-full-scan.service"
INSTALLER = REPO_ROOT / "scripts" / "install.bash"
INSTALL_SMOKE = REPO_ROOT / "tests" / "install-smoke.bash"


def _unit_value(unit: Path, key: str) -> str:
    prefix = f"{key}="
    for row in unit.read_text(encoding="utf-8").splitlines():
        if row.startswith(prefix):
            return row.split("=", 1)[1]
    raise AssertionError(f"Missing {key}= in {unit}")


def _extract_shell_body(exec_start: str) -> str:
    prefix = "/bin/sh -c '"
    assert exec_start.startswith(prefix)
    assert exec_start.endswith("'")
    return exec_start[len(prefix) : -1]


def test_full_scan_timeout_covers_queue_and_scan(tmp_path: Path) -> None:
    unit_seconds = float(_unit_value(SERVICE_UNIT, "TimeoutStartSec"))
    exec_start = _unit_value(SERVICE_UNIT, "ExecStart")

    wait_match = re.search(
        r"wait-for-cpu\s+--max-wait\s+(\d+)\s+--fail-on-timeout", exec_start
    )
    assert wait_match is not None
    max_wait = int(wait_match.group(1))
    assert max_wait == 300

    timeout_match = re.search(r"timeout\s+--kill-after=\d+\s+(\d+)\s+", exec_start)
    assert timeout_match is not None
    scan_cap = int(timeout_match.group(1))
    assert scan_cap == 240

    assert unit_seconds >= max_wait + scan_cap + 60
    assert exec_start.index("wait-for-cpu") < exec_start.index('>"$d/$n.json.tmp"')

    state_root = tmp_path / "state"
    state_dir = state_root / "agent-ops" / "sprawl-full"
    state_dir.mkdir(parents=True)
    home_dir = tmp_path / "home"
    bin_dir = home_dir / ".local" / "bin"
    bin_dir.mkdir(parents=True)

    wait_bin = bin_dir / "wait-for-cpu"
    sprawl_bin = bin_dir / "agent-practice-sprawl"
    wait_bin.write_text('#!/bin/sh\nexit "${FAKE_WAIT_RC:-0}"\n', encoding="utf-8")
    sprawl_bin.write_text(
        '#!/bin/sh\nprintf \'%s\\n\' "$FAKE_JSON"\nexit "${FAKE_SPRAWL_RC:-0}"\n',
        encoding="utf-8",
    )
    if shutil.which("timeout") is None:
        # The unit runs on Linux. macOS has no GNU timeout, and no case here expires.
        timeout_bin = bin_dir / "timeout"
        timeout_bin.write_text('#!/bin/sh\nshift 2\nexec "$@"\n', encoding="utf-8")
        timeout_bin.chmod(0o755)
    wait_bin.chmod(0o755)
    sprawl_bin.chmod(0o755)

    body = _extract_shell_body(exec_start)
    script = body.replace("%S", str(state_root)).replace("%h", str(home_dir))
    published = state_dir / "sample-repo.json"

    root = tmp_path / "sample-repo"

    def run_cmd(
        wait_rc: int, sprawl_rc: int, payload: str
    ) -> subprocess.CompletedProcess[str]:
        env = os.environ.copy()
        env["PATH"] = f"{env['PATH']}:{bin_dir}"
        env["FAKE_WAIT_RC"] = str(wait_rc)
        env["FAKE_SPRAWL_RC"] = str(sprawl_rc)
        env["FAKE_JSON"] = payload
        env["SPRAWL_SCAN_ROOT"] = str(root)
        return subprocess.run(
            ["/bin/sh", "-c", script],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

    unset = run_cmd(0, 0, '{"should_not_write": true}')
    assert (unset.returncode, published.exists()) == (2, False)
    assert "Set SPRAWL_SCAN_ROOT" in unset.stderr
    root.mkdir()
    assert run_cmd(0, 0, '{"ok": true}').returncode == 0
    assert published.read_text(encoding="utf-8").strip() == '{"ok": true}'

    assert run_cmd(0, 1, '{"findings": 1}').returncode == 1
    assert published.read_text(encoding="utf-8").strip() == '{"findings": 1}'

    assert run_cmd(124, 0, '{"should_not_write": true}').returncode == 124
    assert published.read_text(encoding="utf-8").strip() == '{"findings": 1}'

    assert run_cmd(0, 124, '{"partial": true}').returncode == 124
    assert published.read_text(encoding="utf-8").strip() == '{"findings": 1}'


def test_installer_copies_full_scan_units() -> None:
    installer = INSTALLER.read_text(encoding="utf-8")
    assert "copy_timer_units" in installer
    assert 'copy_unit_file "$source" "$units/$unit"' in installer
    assert "agent-sprawl-full-scan.service" in installer
    assert "agent-sprawl-full-scan.timer" in installer
    assert "link_timer_units" not in "\n".join(
        line for line in installer.splitlines() if "agent-sprawl-full-scan" in line
    )

    smoke = INSTALL_SMOKE.read_text(encoding="utf-8")
    assert "[[ -f $sprawl_service && ! -L $sprawl_service ]]" in smoke
    assert "[[ -f $sprawl_timer && ! -L $sprawl_timer ]]" in smoke
    assert "--host none --sprawl-full-scan-timer" in smoke
    assert "--uninstall --sprawl-full-scan-timer" in smoke

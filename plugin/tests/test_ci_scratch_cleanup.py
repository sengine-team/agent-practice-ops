"""just ci isolates TMPDIR into an ao-ci.* subdir and removes it on exit."""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
JUSTFILE = ROOT / "justfile"


def _run_ci_with_stub(
    tmp_path: Path, exit_code: int
) -> tuple[subprocess.CompletedProcess[str], Path, Path]:
    real_just = shutil.which("just")
    assert real_just is not None, "just must be installed"

    caller_tmp = tmp_path / "caller-tmp"
    caller_tmp.mkdir()
    stub_bin = tmp_path / "stub-bin"
    stub_bin.mkdir()
    recorded = tmp_path / "recorded-tmpdir.txt"

    stub_just = stub_bin / "just"
    stub_just.write_text(
        "#!/bin/sh\n"
        "set -eu\n"
        f'printf "%s" "$TMPDIR" > "{recorded}"\n'
        'mkdir -p "$TMPDIR/nested"\n'
        'printf "scratch" > "$TMPDIR/nested/file.txt"\n'
        f"exit {exit_code}\n",
        encoding="utf-8",
    )
    stub_just.chmod(stub_just.stat().st_mode | stat.S_IXUSR)

    env = dict(os.environ)
    env["TMPDIR"] = str(caller_tmp)
    env["PATH"] = f"{stub_bin}:{env.get('PATH', '')}"

    result = subprocess.run(
        (
            real_just,
            "--justfile",
            str(JUSTFILE),
            "--working-directory",
            str(ROOT),
            "ci",
        ),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    seen_tmpdir = Path(recorded.read_text(encoding="utf-8"))
    return result, caller_tmp, seen_tmpdir


def test_just_ci_failing_run_honors_tmpdir_and_leaves_nothing_behind(
    tmp_path: Path,
) -> None:
    result, caller_tmp, seen_tmpdir = _run_ci_with_stub(tmp_path, exit_code=1)

    assert result.returncode == 1
    assert seen_tmpdir.parent == caller_tmp
    assert seen_tmpdir.name.startswith("ao-ci.")
    assert not seen_tmpdir.exists()
    assert list(caller_tmp.iterdir()) == []


def test_just_ci_passing_run_honors_tmpdir_and_leaves_nothing_behind(
    tmp_path: Path,
) -> None:
    result, caller_tmp, seen_tmpdir = _run_ci_with_stub(tmp_path, exit_code=0)

    assert result.returncode == 0
    assert seen_tmpdir.parent == caller_tmp
    assert seen_tmpdir.name.startswith("ao-ci.")
    assert not seen_tmpdir.exists()
    assert list(caller_tmp.iterdir()) == []

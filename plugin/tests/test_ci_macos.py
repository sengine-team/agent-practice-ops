"""scripts/ci-macos.bash turns ci.yml's macOS steps into the guest's script, or refuses."""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "ci-macos.bash"


def plan(workflow: Path | None = None) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    if workflow is not None:
        env["CI_MACOS_WORKFLOW"] = str(workflow)
    return subprocess.run(
        ("bash", str(SCRIPT), "--print-plan"),
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def step_names(text: str) -> list[str]:
    return re.findall(r"^run_step '([^']*)'", text, flags=re.MULTILINE)


def test_real_workflow_runs_exactly_the_macos_steps() -> None:
    result = plan()
    assert result.returncode == 0, result.stderr
    assert step_names(result.stdout) == [
        "Set up uv and Python 3.13",
        "Sync the locked environment",
        "Install just",
        "Install Agent Practice Sprawl",
        "Pytest without Linux host tests",
        "CLI help",
    ]
    assert "export UV_PYTHON='3.13'" in result.stdout
    workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    for selector in re.findall(r"--(?:ignore|deselect)=\S+", workflow):
        assert selector in result.stdout


def test_guest_gets_the_tools_the_hosted_image_ships() -> None:
    lines = plan().stdout.splitlines()
    first_step = next(i for i, row in enumerate(lines) if row.startswith("run_step '"))
    setup = "\n".join(lines[:first_step])
    assert "command -v node" in setup
    assert "command -v zstd" in setup
    assert "shasum -a 256 -c" in setup


WORKFLOW = """\
jobs:
  ci:
    steps:
      - name: Checkout
        uses: actions/checkout@0000 # v4
      - name: Linux only
        if: runner.os == 'Linux'
        run: echo linux
      - name: Not Windows
        if: runner.os != 'Windows'
        shell: bash
        run: |
          pytest -q

      - name: Folded for Windows
        if: runner.os == 'Windows'
        run: >-
          pytest
          one.py
{extra}"""


def write_workflow(tmp_path: Path, extra: str = "") -> Path:
    path = tmp_path / "ci.yml"
    _ = path.write_text(WORKFLOW.format(extra=extra), encoding="utf-8")
    return path


def test_conditions_and_shells_follow_github(tmp_path: Path) -> None:
    result = plan(write_workflow(tmp_path))
    assert result.returncode == 0, result.stderr
    assert step_names(result.stdout) == ["Not Windows"]
    assert "pytest -q\nCI_MACOS_STEP_EOF\n" in result.stdout
    assert "bash --noprofile --norc -eo pipefail" in result.stdout


def test_unknown_condition_is_refused(tmp_path: Path) -> None:
    extra = "      - name: Odd\n        if: matrix.os == 'macos-latest'\n        run: echo odd\n"
    result = plan(write_workflow(tmp_path, extra))
    assert result.returncode != 0
    assert "cannot evaluate if: matrix.os" in result.stderr


def test_unmirrored_step_key_is_refused(tmp_path: Path) -> None:
    extra = (
        "      - name: With env\n        env:\n          A: b\n        run: echo env\n"
    )
    result = plan(write_workflow(tmp_path, extra))
    assert result.returncode != 0
    assert "sets env" in result.stderr


def test_workflow_without_pytest_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "ci.yml"
    _ = path.write_text(
        "jobs:\n  ci:\n    steps:\n      - name: Echo\n        run: echo hi\n",
        encoding="utf-8",
    )
    result = plan(path)
    assert result.returncode != 0
    assert "runs pytest" in result.stderr

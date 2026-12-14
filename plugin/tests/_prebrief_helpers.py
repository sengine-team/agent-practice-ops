"""Git and command fixtures for pre-brief audit tests."""

from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import sys
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    import pytest


def _git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True
    )
    return result.stdout.strip()


def _init_repo(repo: Path) -> None:
    _git(repo, "init", "-q", "-b", "master")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test")
    (repo / "README.md").write_text("hello\n", encoding="utf-8")
    _git(repo, "add", "README.md")
    _git(repo, "commit", "-q", "-m", "init")


def _git_path(bin_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    git = shutil.which("git")
    assert git is not None
    bin_dir.mkdir(parents=True, exist_ok=True)
    bin_dir.joinpath("git").symlink_to(git)
    monkeypatch.setenv("PATH", str(bin_dir))


def _tool_stub(
    bin_dir: Path,
    payload: str,
    code: int,
    *,
    command: str = "agent-practice-sprawl",
    args: list[str] | None = None,
) -> None:
    script = bin_dir / command
    script.write_text(
        f"#!{sys.executable}\n"
        "import sys\n"
        + (f"assert sys.argv[1:] == {args!r}\n" if args is not None else "")
        + f"sys.stdout.write({json.dumps(payload)})\n"
        "sys.stdout.write('\\n')\n"
        f"raise SystemExit({code})\n",
        encoding="utf-8",
    )
    script.chmod(0o755)


def _repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_repo(repo)
    _git_path(tmp_path / "bin", monkeypatch)
    return repo


def _fail_json() -> str:
    row = {
        "kind": "module-budget",
        "identity": "agent_ops.cli",
        "detail": "over budget",
        "severity": "fail",
    }
    return json.dumps({"findings": [row]})


def receipt_verifier(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Callable[[int, str], Path]:
    """Put a fake receipt verifier on PATH and log each invocation."""
    bin_dir = tmp_path / "verify-bin"
    bin_dir.mkdir()
    log, script = tmp_path / "verify.log", bin_dir / "verification-receipt"
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}")

    def install(code: int, body: str) -> Path:
        _ = script.write_text(
            f"#!/bin/sh\nprintf '%s\\n' \"$*\" >> {shlex.quote(str(log))}\n{body}\nexit {code}\n",
            encoding="utf-8",
        )
        script.chmod(0o755)
        return log

    return install

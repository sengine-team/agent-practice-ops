"""Install a built bundle into a new root without touching anything else."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest
from agent_ops import release_bundle

_SOURCE = Path(__file__).resolve().parents[2]


def test_copy_bundle_to_isolated_root(tmp_path: Path) -> None:
    repo = tmp_path / "repo"

    def git(*args: str) -> str:
        return subprocess.check_output(["git", "-C", str(repo), *args], text=True)

    for name in (".claude-plugin", ".agents/plugins", "plugin/scripts"):
        (repo / name).mkdir(parents=True)
        _ = (repo / name / "marker").write_text("x\n", encoding="utf-8")
    launcher = repo / "plugin/scripts/agent-ops"
    _ = launcher.write_text("#!/bin/sh\necho installed\n", encoding="utf-8")
    launcher.chmod(0o755)
    _ = subprocess.run(["git", "init", "-q", str(repo)], check=True)
    _ = git("config", "user.name", "Test")
    _ = git("config", "user.email", "test@example.invalid")
    _ = git("add", ".")
    _ = git("commit", "-qm", "provider")
    _ = git("update-ref", "refs/remotes/origin/master", "HEAD")
    commit = git("rev-parse", "HEAD").strip()
    artifact = release_bundle.build(repo, tmp_path / "store", commit)

    root = tmp_path / "home"
    _ = subprocess.run(
        [
            "bash",
            str(_SOURCE / "scripts/install.bash"),
            "--bundle",
            str(artifact),
            "--root",
            str(root),
        ],
        check=True,
    )

    installed = root / ".local/bin/agent-ops"
    assert installed.resolve().is_relative_to(root / release_bundle.PROVIDER / commit)
    assert subprocess.check_output([str(installed)], text=True) == "installed\n"
    # The copy is standalone: changing the source does not change what runs.
    _ = launcher.write_text("#!/bin/sh\necho changed\n", encoding="utf-8")
    assert subprocess.check_output([str(installed)], text=True) == "installed\n"
    with pytest.raises(ValueError, match="absent"):
        _ = release_bundle.copy_bundle(artifact, root)


@pytest.mark.parametrize("gnu", [True, False])
def test_path_tools_are_chosen_by_capability(tmp_path: Path, *, gnu: bool) -> None:
    """A real GNU failure stops with its message; only other tools use Python."""
    version = "exit 0" if gnu else "exit 1"
    for tool in ("realpath", "mv"):
        fake = tmp_path / tool
        _ = fake.write_text(
            f'#!/bin/sh\n[ "$1" = --version ] && {version}\n'
            f"echo '{tool}: broken' >&2\nexit 1\n",
            encoding="utf-8",
        )
        fake.chmod(0o755)
    script = (_SOURCE / "scripts/install.bash").read_text(encoding="utf-8")
    start = script.index("# Stock macOS has neither")
    helpers = script[start : script.index("copy_unit_file()")]
    source = tmp_path / "source"
    _ = source.write_text("x", encoding="utf-8")
    for call in (
        ["real_path", str(source)],
        ["plain_path", str(source)],
        ["rename_over", str(source), str(tmp_path / "dest")],
    ):
        done = subprocess.run(
            ["bash", "-c", f'{helpers}\n"$@"', "bash", *call],
            env={"PATH": f"{tmp_path}:{os.environ['PATH']}"},
            capture_output=True,
            text=True,
            check=False,
        )
        assert (done.returncode != 0) is gnu, done.stderr
        assert ("broken" in done.stderr) is gnu

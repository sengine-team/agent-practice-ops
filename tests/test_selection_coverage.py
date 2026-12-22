"""Exercise the real Sprawl selector against an isolated Git baseline."""

import json
import os
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/selection_coverage.py"
CONFIG = """
[growth]
source = ["src/*.py"]
tests = ["plugin/tests/**"]
[[module]]
name = "core"
paths = ["src/core.py"]
tests = ["plugin/tests/test_core.py"]
consumers = ["api"]
budget_lines = 10
reason = "fixture"
[[module]]
name = "api"
paths = ["src/api.py"]
tests = ["plugin/tests/test_api*.py"]
budget_lines = 10
reason = "fixture"
"""


class CoverageTest(unittest.TestCase):
    def setUp(self) -> None:
        self.scratch = Path(self.enterContext(TemporaryDirectory()))
        self.repo = self.scratch / "ops"
        self.repo.mkdir()
        shutil.copy(SCRIPT.parent.parent / "justfile", self.repo)
        common = subprocess.check_output(
            ["git", "rev-parse", "--git-common-dir"],
            cwd=SCRIPT.parent.parent,
            text=True,
        ).strip()
        lib = (
            SCRIPT.parent.parent / common
        ).resolve().parent.parent / "agent-practice-sprawl/scripts/lib"
        self.env = {"SPRAWL_LIB": str(lib), **os.environ}
        self.config = self.repo / "agent-practice-sprawl.toml"
        self.config.write_text(CONFIG)
        for name in (
            "src/core.py",
            "src/api.py",
            "src/unknown.py",
            "plugin/tests/test_core.py",
            "plugin/tests/test_api.py",
            "plugin/tests/test_other.py",
        ):
            path = self.repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()
        for args in (
            ["init", "-q", "-b", "master"],
            ["add", "."],
            [
                "-c",
                "user.name=Tester",
                "-c",
                "user.email=test@example.invalid",
                "commit",
                "--no-gpg-sign",
                "-qm",
                "base",
            ],
        ):
            subprocess.run(
                ["git", "-c", f"core.hooksPath={self.repo / 'no-hooks'}", *args],
                cwd=self.repo,
                check=True,
            )

    def report(self, code: int) -> dict:
        result = subprocess.run(
            [sys.executable, "-I", str(SCRIPT), "--base", "HEAD", "--json"],
            env=self.env,
            cwd=self.repo,
            text=True,
            capture_output=True,
            check=False,
        )
        assert result.returncode == code, result.stderr + result.stdout
        return json.loads(result.stdout)

    @unittest.skipUnless(os.name == "posix", "POSIX just recipes")
    def test_default_recipe_uses_sibling_even_with_old_cli(self) -> None:
        if not (
            Path(self.env["SPRAWL_LIB"]).parent / "agent_practice_sprawl_main.py"
        ).is_file():
            self.skipTest("needs a Sprawl source checkout")
        sibling = self.scratch / "agent-practice-sprawl"
        sibling.symlink_to(
            Path(self.env["SPRAWL_LIB"]).resolve().parent.parent,
            target_is_directory=True,
        )
        bindir = self.scratch / "bin"
        bindir.mkdir()
        for name, script in (
            ("uv", 'printf "%s\\n" "$@"'),
            ("agent-practice-sprawl", "exit 2"),
        ):
            stub = bindir / name
            stub.write_text("#!/bin/sh\n" + script + "\n")
            stub.chmod(0o755)
        env = dict(
            os.environ,
            XDG_STATE_HOME=str(self.scratch / "state"),
            XDG_RUNTIME_DIR=str(self.scratch),
            PATH=f"{bindir}:{os.environ['PATH']}",
        )
        env.pop("SPRAWL_BIN", None)
        env.pop("SPRAWL_LIB", None)
        (self.repo / "src/core.py").write_text("# edit")

        def selected() -> list[str]:
            return subprocess.check_output(
                ["just", "test-changed", "HEAD"], cwd=self.repo, env=env, text=True
            ).splitlines()[4:]

        assert selected() == [
            "./plugin/tests/test_api.py",
            "./plugin/tests/test_core.py",
        ]
        self.config.write_text(CONFIG + "\n")
        assert selected() == ["plugin/tests"]

    def test_real_direct_consumer_and_unmapped_fallback(self) -> None:
        report = self.report(0)
        assert report["before"] == report["after"]
        assert report["after"]["scoped"] == 2
        assert report["after"]["median_tests"] == 1.5
        assert report["paths"]["src/core.py"]["tests"] == [
            "plugin/tests/test_api.py",
            "plugin/tests/test_core.py",
        ]
        assert "unmapped path" in report["paths"]["src/unknown.py"]["reason"]

    def test_missing_consumer_tests_and_new_positive_do_not_cancel(self) -> None:
        self.config.write_text(
            CONFIG.replace('tests = ["plugin/tests/test_api*.py"]', "tests = []")
            .replace('"src/core.py"]', '"src/core.py", "src/unknown.py"]')
            .replace('consumers = ["api"]', "consumers = []")
        )
        report = self.report(1)
        assert report["before"]["scoped"] == report["after"]["scoped"]
        assert report["regressions"]["src/api.py"] == "module without tests: api"

    def test_dropping_source_from_measurement_is_a_regression(self) -> None:
        self.config.write_text(CONFIG.replace("src/*.py", "src/core.py"))
        report = self.report(1)
        assert report["regressions"] == {"src/api.py": "dropped from measured source"}

    def test_removed_consumer_has_a_review_diagnostic(self) -> None:
        self.config.write_text(CONFIG.replace('consumers = ["api"]', "consumers = []"))
        report = self.report(0)
        assert report["removed_tests"] == {"src/core.py": ["plugin/tests/test_api.py"]}

    def test_removed_file_regresses_direct_consumers(self) -> None:
        (self.repo / "plugin/tests/test_api.py").unlink()
        report = self.report(1)
        assert "unsafe or missing test" in report["regressions"]["src/core.py"]

    def test_wildcard_cannot_count_entire_suite_as_scoped(self) -> None:
        self.config.write_text(CONFIG.replace("test_api*.py", "*.py"))
        report = self.report(1)
        assert report["after"]["scoped"] == 0
        assert "entire pytest suite" in report["regressions"]["src/core.py"]


if __name__ == "__main__":
    unittest.main()

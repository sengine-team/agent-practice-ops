"""Rehearse the merge, pre-install and post-install gates against a scratch install.

Each test runs the real ``install.sh`` with its own HOME, a local bare origin and
every gate set to enforce unless the test says otherwise.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from agent_ops import (
    briefs,
    dispatch_worktree,
    dispatch_worktree_merge,
    merge_hold_gate,
)
from agent_ops.verification_links import LinkDraft, active_links, add_links

_SOURCE = Path(__file__).resolve().parents[2]
_PLAN = "docs/plans/sample.md"
_PAGE = "docs/features/sample.md"
_PROVIDERS = ".local/share/agent-practices/host-providers/agent-practice-ops"
_RULES = ("plan-unit", "pre-install", "post-install")
_LIVE = '{ kind = "live", argv = ["agent-ops", "--help"], expect = "usage:" }'
_BAD_LIVE = _LIVE.replace("usage:", "NEVER PRINTED")
_HELP = (
    '{ kind = "cli", argv = ["plugin/scripts/agent-ops", "consolidate", "--help"],'
    ' expect = "--division" }'
)


def _path(name: str) -> str:
    return f'{{ kind = "path", path = "{name}" }}'


def _contract(*checks: str) -> str:
    return (
        "# Sample\n\n## Units\n\n| id | title |\n| --- | --- |\n| u1 | Sample |\n\n"
        '## Acceptance contract\n\n```toml\n[[unit]]\nid = "u1"\n'
        f"check = [{', '.join(checks)}]\n```\n"
    )


def _script(path: Path, body: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    _ = path.write_text(f"#!/usr/bin/env bash\n{body}\n", encoding="utf-8")
    path.chmod(0o755)


@dataclass(frozen=True)
class Host:
    """One scratch machine: a checkout, its bare origin and an empty HOME."""

    root: Path
    _verified: set[str] = field(default_factory=set, repr=False, compare=False)

    @property
    def repo(self) -> Path:
        return self.root / "r"

    @property
    def home(self) -> Path:
        return self.root / "h"

    @property
    def state(self) -> Path:
        return self.home / ".local/state/agent-ops"

    @property
    def command(self) -> Path:
        return self.home / ".local/bin/agent-ops"

    def git(self, *args: str) -> str:
        return subprocess.run(
            ["git", "-C", str(self.repo), *args],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()

    def publish(self, files: dict[str, str], *, link: bool = True) -> str:
        for name, text in files.items():
            path = self.repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            _ = path.write_text(text, encoding="utf-8")
        _ = self.git("add", "-A")
        _ = self.git("commit", "-qm", "change")
        _ = self.git("push", "-q", "origin", "master")
        commit = self.git("rev-parse", "HEAD")
        if link:
            _ = add_links(LinkDraft(self.repo, (commit,), _PLAN, "u1", "d-0", "test"))
        return commit

    def install(self, *args: str) -> subprocess.CompletedProcess[str]:
        hosts = () if "--host" in args else ("--cli-only",)
        return subprocess.run(
            [str(self.repo / "install.sh"), *hosts, *args],
            capture_output=True,
            text=True,
            check=False,
            timeout=240,
        )

    def installed(self) -> str | None:
        """The commit the installed command runs, or None when there is none."""
        if not self.command.is_symlink():
            return None
        commit = self.command.readlink().parents[2].name
        assert self.command.is_file()
        assert os.access(self.command, os.X_OK)
        if commit not in self._verified:
            assert subprocess.run([self.command, "--help"], check=False).returncode == 0
            self._verified.add(commit)
        return commit

    def receipts(self, mode: str, commit: str) -> list[str]:
        path = self.state / "verification/receipts.jsonl"
        rows = [json.loads(line) for line in path.read_text().splitlines()]
        return [r["id"] for r in rows if (r["mode"], r["commit"]) == (mode, commit)]

    def briefs(self, severity: str) -> list[briefs.Brief]:
        found = briefs.list_briefs("agent-practice", state_dir=self.state)
        return [b for b in found if b.severity == severity]

    def host_calls(self) -> str:
        """Every command the installer gave the agent host and Herdr stubs."""
        logs = (self.root / "agy.log", self.root / "herdr.log")
        return "".join(p.read_text(encoding="utf-8") for p in logs if p.exists())

    def shim(self, name: str, body: str) -> None:
        """Put a wrapper ahead of a real command; ``$real`` names the real one."""
        real = shutil.which(name) or "false"
        _script(self.root / "b" / name, f'real="{real}"\n{body}')


def _set_rules(host: Host, mode: str) -> None:
    path = host.home / ".config/agent-ops/config.toml"
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = "".join(f'{rule} = "{mode}"\n' for rule in _RULES)
    _ = path.write_text(f"[rules]\n{lines}", encoding="utf-8")


@pytest.fixture(scope="module")
def _template_origin(tmp_path_factory: pytest.TempPathFactory) -> Path:
    root = tmp_path_factory.mktemp("install-rehearsal-template")
    repo, origin = root / "r", root / "o.git"
    repo.mkdir()
    skip = shutil.ignore_patterns("tests", "__pycache__", "dashboard_web")
    for name in (".claude-plugin", ".agents/plugins", "plugin"):
        _ = shutil.copytree(_SOURCE / name, repo / name, ignore=skip)
    (repo / "scripts").mkdir()
    for name in ("install.sh", "scripts/install.bash"):
        _ = shutil.copy2(_SOURCE / name, repo / name)
    _ = subprocess.run(
        ["git", "init", "-q", "--bare", "-b", "master", str(origin)], check=True
    )
    for args in (
        ("init", "-q", "-b", "master"),
        ("config", "user.name", "Test"),
        ("config", "user.email", "test@example.invalid"),
        ("remote", "add", "origin", str(origin)),
        ("add", "-A"),
        ("commit", "-qm", "base"),
        ("push", "-q", "origin", "master"),
    ):
        _ = subprocess.run(["git", "-C", str(repo), *args], check=True)
    shutil.rmtree(repo)
    return origin


@pytest.fixture
def host(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, _template_origin: Path
) -> Host:
    made = Host(tmp_path)
    for path in (made.home, tmp_path / "b", tmp_path / "t"):
        path.mkdir()
    for name in tuple(os.environ):
        if name.startswith(("XDG_", "AOPS_", "GIT_")):
            monkeypatch.delenv(name)
    monkeypatch.setenv("HOME", str(made.home))
    for name, sub in (("STATE", "state"), ("DATA", "share")):
        monkeypatch.setenv(f"XDG_{name}_HOME", str(made.home / ".local" / sub))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(made.home / ".config"))
    monkeypatch.setenv("TMPDIR", str(tmp_path / "t"))
    monkeypatch.setenv("PATH", f"{tmp_path / 'b'}{os.pathsep}{os.environ['PATH']}")
    for name in ("claude", "grok", "systemctl"):
        made.shim(name, "exit 127")
    for name in ("agy", "herdr"):
        made.shim(name, f'printf "%s\\n" "$*" >>"{tmp_path}/{name}.log"')
    _set_rules(made, "enforce")
    origin = tmp_path / "o.git"
    _ = subprocess.run(
        ["git", "clone", "-q", "--bare", "--local", str(_template_origin), str(origin)],
        check=True,
    )
    _ = subprocess.run(
        ["git", "clone", "-q", "--local", str(origin), str(made.repo)], check=True
    )
    _ = made.git("config", "user.name", "Test")
    _ = made.git("config", "user.email", "test@example.invalid")
    return made


def _assert_rolled_back(
    host: Host,
    done: subprocess.CompletedProcess[str],
    refused: str,
    restored: str | None,
) -> briefs.Brief:
    """The refused commit is not installed and one blocker names both receipts."""
    assert done.returncode == 1, done.stderr
    outcome = "rolled back" if restored else "no earlier install to restore"
    assert outcome in done.stderr
    assert host.installed() == restored
    [blocker] = host.briefs("blocker")
    assert refused[:12] in blocker.title
    pre = re.search(r"pre_receipts=(\S+)", blocker.summary)
    post = re.search(r"post_receipts=(\S+)", blocker.summary)
    assert pre is not None
    assert post is not None, blocker.summary
    assert pre[1] in host.receipts("sha", refused)
    assert post[1].startswith("v-")
    return blocker


def _claim(host: Host, dispatch: str, files: tuple[str, ...]) -> str:
    """Build a dispatch that claims u1, then ask the integrator to merge it."""
    made = dispatch_worktree.prepare_build_worktree(
        host.repo, dispatch, "practice", f"agent-{dispatch}", state_dir=host.state
    )
    assert made is not None
    record = dispatch_worktree.record_goal(made, "task", plan_links=((_PLAN, "u1"),))
    assert record is not None
    tree = Path(record.worktree)
    for name in files:
        _ = (tree / name).write_text("ok\n", encoding="utf-8")
    for args in (("add", "."), ("commit", "-qm", "work")):
        _ = subprocess.run(["git", "-C", str(tree), *args], check=True)
    tip = subprocess.check_output(
        ["git", "-C", str(tree), "rev-parse", "HEAD"], text=True
    )
    _ = briefs.add_brief(
        briefs.BriefInput(
            "practice",
            f"gate: pass {dispatch}",
            f"done commit: {tip.strip()}",
            "info",
            host.repo.name,
            dispatch,
        ),
        state_dir=host.state,
    )
    return dispatch_worktree_merge.integrate_dispatch(
        record, state_dir=host.state, agent_statuses={}
    ).outcome


def test_claimed_merge_then_matching_install_passes(host: Host) -> None:
    checks = (_path("a.txt"), _path("b.txt"), _LIVE)
    _ = host.publish({_PLAN: _contract(*checks)}, link=False)

    assert _claim(host, "d-pass", ("a.txt", "b.txt")) == "merged"
    [link] = active_links()
    commit = host.git("rev-parse", "HEAD")
    assert (link.unit, link.commit) == ("u1", commit)
    assert host.git("rev-parse", "origin/master") == commit

    done = host.install("--host", "agy", "--delivers", _PLAN)

    assert done.returncode == 0, done.stderr
    assert host.installed() == commit
    assert host.receipts("sha", commit)
    [live] = host.receipts("live", commit)
    text = (host.state / "verification/receipts.jsonl").read_text(encoding="utf-8")
    [row] = [r for r in map(json.loads, text.splitlines()) if r["id"] == live]
    assert [unit["verdict"] for unit in row["units"]] == ["shipped"]
    assert {check["outcome"] for check in row["units"][0]["checks"]} == {"pass"}
    assert host.briefs("blocker") == []
    assert "plugin install" in host.host_calls()


def test_partial_claim_is_held_with_its_failed_check_and_receipt(host: Host) -> None:
    before = host.publish({_PLAN: _contract(_path("a.txt"), _path("b.txt"))})

    assert _claim(host, "d-part", ("a.txt",)) == "pending"

    [hold] = merge_hold_gate.load_holds(host.state)
    assert hold.reason == "plan-unit"
    assert "u1 (partial)" in hold.detail
    assert "b.txt" in hold.detail
    assert "receipt v-" in hold.detail
    assert host.git("rev-parse", "HEAD") == before


def test_feature_page_and_cli_drift_refuses_the_install(host: Host) -> None:
    first = host.publish({_PLAN: _contract(_LIVE), _PAGE: _contract(_HELP)})
    _ = add_links(LinkDraft(host.repo, (first,), _PAGE, "u1", "d-0", "test"))
    delivers = ("--delivers", _PLAN, "--delivers", _PAGE)
    assert host.install(*delivers).returncode == 0
    source = host.repo / "plugin/scripts/agent_ops/consolidate_cli.py"
    text = source.read_text(encoding="utf-8")
    assert '"--division"' in text
    changed = host.publish(
        {
            "plugin/scripts/agent_ops/consolidate_cli.py": text.replace(
                '"--division"', '"--group", dest="division"'
            )
        }
    )

    done = host.install(*delivers)

    assert done.returncode == 1
    assert f"regressed unit {_PAGE}#u1" in done.stderr
    assert host.installed() == first
    assert not (host.home / _PROVIDERS / changed).exists()


def test_failed_live_check_rolls_back_command_and_hosts(host: Host) -> None:
    first = host.publish({_PLAN: _contract(_path("install.sh"), _LIVE)})
    assert host.install("--delivers", _PLAN).returncode == 0
    second = host.publish({_PLAN: _contract(_path("install.sh"), _BAD_LIVE)})

    done = host.install("--host", "agy", "--delivers", "none")

    blocker = _assert_rolled_back(host, done, second, first)
    assert host.receipts("live", second)[0] in blocker.summary
    assert f"live check failed for {_PLAN}#u1" in blocker.summary
    # The refused commit must not stay registered with an agent host either.
    assert "install" not in host.host_calls()


def test_changed_live_commit_rolls_back(host: Host) -> None:
    first = host.publish({_PLAN: _contract(_LIVE)})
    assert host.install("--delivers", _PLAN).returncode == 0
    second = host.publish({"note.txt": "x\n"})
    # Another writer repoints the command straight after this install links it.
    old = host.home / _PROVIDERS / first / "plugin/scripts/agent-ops"
    host.shim(
        "ln",
        f'"$real" "$@"\nif [[ $* == *"{second}"* ]]; then '
        f'"$real" -sfnT -- "{old}" "${{@: -1}}"; fi',
    )

    done = host.install("--delivers", _PLAN)

    blocker = _assert_rolled_back(host, done, second, first)
    assert f"live commit {first[:12]} differs" in blocker.summary
    assert host.receipts("live", first)[-1] in blocker.summary


def test_unit_absent_from_the_live_receipt_rolls_back(host: Host) -> None:
    first = host.publish({_PLAN: _contract(_LIVE)})
    assert host.install("--delivers", _PLAN).returncode == 0
    second = host.publish({"note.txt": "x\n"})
    # Give the pre-install receipt a unit that the live run will not report.
    add_unit = (
        "import json,sys;p=sys.argv[1];d=json.load(open(p));"
        "d['receipts'][0]['units'].append({'id':'u2','checks':[]});"
        "json.dump(d,open(p,'w'))"
    )
    host.shim(
        "python3",
        'for word in "$@"; do if [[ $word == *agent-ops-pre-gate* ]]; then pre=$word; fi; done\n'
        'if [[ $* == *post-gate.json* ]]; then "$real" -c '
        f'"{add_unit}" "$pre"; fi\nexec "$real" "$@"',
    )

    done = host.install("--delivers", _PLAN)

    blocker = _assert_rolled_back(host, done, second, first)
    assert f"unit {_PLAN}#u2 missing from post-install receipt" in blocker.summary


def test_install_needs_a_full_result_for_the_exact_commit(host: Host) -> None:
    policy = "version = 1\nenabled = true\n"
    commit = host.publish(
        {_PLAN: _contract(_LIVE), "agent-ops-verification.toml": policy}
    )

    done = host.install("--delivers", _PLAN)

    assert done.returncode == 1
    assert f"Missing full ci verification for {commit}" in done.stderr
    assert host.installed() is None


def test_install_prints_a_plan_that_is_not_fully_shipped(host: Host) -> None:
    _ = host.publish({_PLAN: _contract(_path("install.sh"), _path("gone.txt"))})

    done = host.install("--delivers", "none")

    assert done.returncode == 0, done.stderr
    assert f"not fully shipped: {_PLAN}" in done.stderr
    assert host.briefs("info") == []


def test_refused_first_install_leaves_no_command(host: Host) -> None:
    commit = host.publish({_PLAN: _contract(_path("install.sh"), _BAD_LIVE)})

    done = host.install("--delivers", "none")

    _ = _assert_rolled_back(host, done, commit, None)


def test_reinstalling_a_bad_commit_rolls_back_to_the_one_before(host: Host) -> None:
    first = host.publish({_PLAN: _contract(_path("install.sh"), _LIVE)})
    assert host.install("--delivers", _PLAN).returncode == 0
    second = host.publish({_PLAN: _contract(_path("install.sh"), _BAD_LIVE)})
    _set_rules(host, "observe")
    assert host.install("--delivers", "none").returncode == 0
    assert host.installed() == second
    assert host.briefs("blocker") == []
    assert any("would-refuse" in b.title for b in host.briefs("info"))
    _set_rules(host, "enforce")

    done = host.install("--delivers", "none")

    _ = _assert_rolled_back(host, done, second, first)


def test_refused_install_keeps_the_regression_baseline(host: Host) -> None:
    first = host.publish({_PLAN: _contract(_path("a.txt"), _LIVE), "a.txt": "a\n"})
    assert host.install("--delivers", _PLAN).returncode == 0
    _ = host.publish({_PLAN: _contract(_path("a.txt"), _BAD_LIVE)})
    assert host.install("--delivers", "none").returncode == 1
    (host.repo / "a.txt").unlink()
    _ = host.publish({_PLAN: _contract(_path("a.txt"), _LIVE)})

    done = host.install("--delivers", "none")

    assert done.returncode == 1, done.stderr
    assert f"regressed unit {_PLAN}#u1: was shipped on live" in done.stderr
    assert host.installed() == first


def test_post_install_gate_that_crashes_rolls_back(host: Host) -> None:
    first = host.publish({_PLAN: _contract(_LIVE)})
    assert host.install("--delivers", _PLAN).returncode == 0
    second = host.publish({"note.txt": "x\n"})
    host.shim(
        "python3",
        'if [[ $* == *post-gate.json* ]]; then echo crashed >&2; exit 1; fi\nexec "$real" "$@"',
    )

    done = host.install("--delivers", _PLAN)

    assert done.returncode == 1
    assert host.installed() == first
    [blocker] = host.briefs("blocker")
    assert second[:12] in blocker.title
    assert host.receipts("sha", second)[0] in blocker.summary
    assert "no result" in blocker.summary


def test_interrupted_check_puts_the_previous_command_back(host: Host) -> None:
    first = host.publish({_PLAN: _contract(_LIVE)})
    assert host.install("--delivers", _PLAN).returncode == 0
    _ = host.publish({"note.txt": "x\n"})
    host.shim(
        "python3",
        'if [[ $* == *post-gate.json* ]]; then kill -TERM $PPID; exit 0; fi\nexec "$real" "$@"',
    )

    done = host.install("--delivers", _PLAN)

    assert done.returncode == -15
    assert host.installed() == first


def _good_then_bad(host: Host) -> tuple[str, str]:
    """Install a good commit, then publish one whose live check fails."""
    first = host.publish({_PLAN: _contract(_LIVE)})
    assert host.install("--delivers", _PLAN).returncode == 0
    return first, host.publish({_PLAN: _contract(_path("install.sh"), _BAD_LIVE)})


def test_rollback_removes_a_command_whose_old_build_is_gone(host: Host) -> None:
    first, second = _good_then_bad(host)
    (host.home / _PROVIDERS / first / "plugin/scripts/agent-ops").unlink()

    done = host.install("--delivers", "none")

    _ = _assert_rolled_back(host, done, second, None)
    assert not host.command.is_symlink()


def test_failed_rollback_still_files_the_blocker(host: Host) -> None:
    first, second = _good_then_bad(host)
    host.shim("ln", f'if [[ $* == *"/{first}/"* ]]; then exit 1; fi\nexec "$real" "$@"')

    done = host.install("--delivers", "none")

    assert done.returncode == 1
    assert host.installed() == second
    [blocker] = host.briefs("blocker")
    assert "the refused build is still installed" in blocker.title


def test_install_after_a_killed_one_reports_it_and_skips_its_build(host: Host) -> None:
    first, second = _good_then_bad(host)
    host.shim(
        "python3",
        'if [[ $* == *post-gate.json* ]]; then kill -KILL $PPID; exit 0; fi\nexec "$real" "$@"',
    )
    assert host.install("--delivers", "none").returncode == -9
    assert host.installed() == second
    (host.root / "b/python3").unlink()
    third = host.publish({"note.txt": "x\n"})

    done = host.install("--delivers", "none")

    _ = _assert_rolled_back(host, done, third, first)
    assert f"install of {second} did not finish" in done.stderr
    # A refused install settles nothing about the killed one; a completed one does.
    again = host.install("--delivers", "none")
    assert f"install of {second} did not finish" in again.stderr
    _set_rules(host, "observe")
    assert host.install("--delivers", "none").returncode == 0
    assert "did not finish" not in host.install("--delivers", "none").stderr


def test_refused_reinstall_is_not_a_later_rollback_target(host: Host) -> None:
    first, _ = _good_then_bad(host)
    _set_rules(host, "observe")
    assert host.install("--delivers", "none").returncode == 0
    _set_rules(host, "enforce")
    assert host.install("--delivers", "none").returncode == 1
    assert host.installed() == first
    _ = host.publish({"note.txt": "x\n"})

    assert host.install("--delivers", "none").returncode == 1

    assert host.installed() == first


@pytest.mark.parametrize("stop", ["kill -TERM $PPID", "exit 3"])
def test_stop_at_an_agent_host_names_the_moved_hosts(host: Host, stop: str) -> None:
    first = host.publish({_PLAN: _contract(_LIVE)})
    assert host.install("--delivers", _PLAN).returncode == 0
    second = host.publish({"note.txt": "x\n"})
    host.shim("agy", f'if [[ $* == "plugin install"* ]]; then {stop}; fi')

    done = host.install("--host", "agy", "--delivers", _PLAN)

    assert done.returncode != 0
    assert host.installed() == first
    [blocker] = host.briefs("blocker")
    assert second[:12] in blocker.title
    assert "agent hosts that may have moved: agy" in blocker.summary
    assert blocker.summary in done.stderr


def test_refused_install_without_the_command_changes_nothing(host: Host) -> None:
    first, _ = _good_then_bad(host)

    done = host.install("--host", "agy", "--skip-cli", "--delivers", "none")

    assert done.returncode == 1
    assert "nothing was changed" in done.stderr
    assert host.installed() == first
    assert "plugin install" not in host.host_calls()


def _unfinished(host: Host) -> Path:
    return host.home / _PROVIDERS / ".install-unfinished"


def test_interrupted_install_keeps_the_build_the_owner_chose(host: Host) -> None:
    first = host.publish({_PLAN: _contract(_LIVE)})
    assert host.install("--delivers", _PLAN).returncode == 0
    _ = host.publish({"note.txt": "x\n"})
    assert host.install("--delivers", _PLAN).returncode == 0
    host.command.unlink()
    host.command.symlink_to(host.home / _PROVIDERS / first / "plugin/scripts/agent-ops")
    _ = host.publish({"note.txt": "y\n"})
    host.shim("agy", 'if [[ $* == "plugin install"* ]]; then exit 3; fi')

    done = host.install("--host", "agy", "--delivers", _PLAN)

    assert done.returncode != 0
    assert host.installed() == first


def test_failed_history_edit_still_files_the_blocker(host: Host) -> None:
    first, second = _good_then_bad(host)
    host.shim("sed", 'if [[ $1 == -Ei ]]; then exit 4; fi\nexec "$real" "$@"')

    done = host.install("--delivers", "none")

    assert done.returncode == 1
    assert host.installed() == first
    [blocker] = host.briefs("blocker")
    assert second[:12] in blocker.title
    assert "install history" in done.stderr


def test_uninstall_clears_the_unfinished_marker(host: Host) -> None:
    _ = host.publish({_PLAN: _contract(_LIVE)})
    assert host.install("--delivers", _PLAN).returncode == 0
    _ = _unfinished(host).write_text(f"{'0' * 40} command\n", encoding="utf-8")

    done = host.install("--uninstall")

    assert done.returncode == 0, done.stderr
    assert not _unfinished(host).exists()


def test_stopped_check_without_the_command_leaves_no_marker(host: Host) -> None:
    _ = host.publish({_PLAN: _contract(_LIVE)})
    assert host.install("--delivers", _PLAN).returncode == 0
    _ = host.publish({"note.txt": "x\n"})
    host.shim(
        "python3",
        'if [[ $* == *post-gate.json* ]]; then kill -TERM $PPID; exit 0; fi\nexec "$real" "$@"',
    )

    done = host.install("--host", "agy", "--skip-cli", "--delivers", _PLAN)

    assert done.returncode == -15
    assert not _unfinished(host).exists()


def test_install_warns_about_a_timeout_on_a_plan_it_does_not_deliver(
    host: Host,
) -> None:
    limits = host.repo / "plugin/scripts/agent_ops/verification_scratch.py"
    text = limits.read_text(encoding="utf-8")
    assert "check_seconds: float = 300.0" in text
    entry = host.repo / "plugin/scripts/agent-ops"
    head = "import sys\n"
    body = entry.read_text(encoding="utf-8")
    assert head in body
    commit = host.publish(
        {
            str(limits.relative_to(host.repo)): text.replace(
                "check_seconds: float = 300.0", "check_seconds: float = 1.0"
            ),
            str(entry.relative_to(host.repo)): body.replace(
                head,
                f"{head}if '--slow' in sys.argv:\n    os.execlp('sleep', 'sleep', '30')\n",
            ),
            _PLAN: _contract(
                '{ kind = "cli", argv = ["plugin/scripts/agent-ops", "--slow"],'
                ' expect = "x" }'
            ),
        }
    )

    done = host.install("--delivers", "none")

    assert done.returncode == 0, done.stderr
    assert f"pre-install: warning: could not check {_PLAN}#u1" in done.stderr
    assert f"post-install: warning: could not check {_PLAN}#u1" in done.stderr
    assert host.installed() == commit


def test_blocker_that_cannot_be_filed_is_printed(host: Host) -> None:
    first = host.publish({_PLAN: _contract(_LIVE)})
    assert host.install("--delivers", _PLAN).returncode == 0
    _ = host.publish({_PLAN: _contract(_path("install.sh"), _BAD_LIVE)})
    _ = shutil.rmtree(host.state / "briefs", ignore_errors=True)
    _ = (host.state / "briefs").write_text("not a directory\n", encoding="utf-8")

    done = host.install("--delivers", "none")

    assert done.returncode == 1
    assert host.installed() == first
    assert "could not file" in done.stderr
    assert "post_receipts=v-" in done.stderr


if sys.platform == "darwin":
    pytest.skip("the installer needs GNU coreutils", allow_module_level=True)


def test_hanging_installed_command_rolls_back_even_when_nothing_is_delivered(
    host: Host,
) -> None:
    first = host.publish({_PLAN: _contract(_LIVE)})
    assert host.install("--delivers", _PLAN).returncode == 0
    limits = host.repo / "plugin/scripts/agent_ops/verification_scratch.py"
    entry = host.repo / "plugin/scripts/agent-ops"
    hang = "if sys.argv[1:] == ['consolidate', '--help']:\n    os.execlp('sleep', 'sleep', '30')\n"
    second = host.publish(
        {
            str(limits.relative_to(host.repo)): limits.read_text(
                encoding="utf-8"
            ).replace("check_seconds: float = 300.0", "check_seconds: float = 1.0"),
            str(entry.relative_to(host.repo)): entry.read_text(
                encoding="utf-8"
            ).replace("import sys\n", f"import sys\n{hang}"),
            _PLAN: _contract(
                '{ kind = "live", argv = ["agent-ops", "consolidate", "--help"],'
                ' expect = "--division" }'
            ),
        }
    )

    done = host.install("--delivers", "none")

    blocker = _assert_rolled_back(host, done, second, first)
    assert "could not check" in blocker.summary


_KILL_AT_AGY = 'if [[ $* == "plugin install"* ]]; then kill -KILL $PPID; fi'


def test_hosts_only_install_keeps_the_killed_command_unproven(host: Host) -> None:
    _, second = _good_then_bad(host)
    host.shim(
        "python3",
        'if [[ $* == *post-gate.json* ]]; then kill -KILL $PPID; exit 0; fi\nexec "$real" "$@"',
    )
    assert host.install("--delivers", "none").returncode == -9
    (host.root / "b/python3").unlink()
    _ = host.publish({_PLAN: _contract(_LIVE)})

    hosts_only = host.install("--host", "agy", "--skip-cli", "--delivers", _PLAN)

    assert hosts_only.returncode == 0, hosts_only.stderr
    assert host.installed() == second
    _ = host.publish({"note.txt": "x\n"})
    host.shim("agy", 'if [[ $* == "plugin install"* ]]; then exit 3; fi')
    done = host.install("--host", "agy", "--delivers", _PLAN)
    assert f"install of {second} did not finish" in done.stderr
    assert host.installed() != second


def test_failed_host_after_a_hosts_only_install_does_not_claim_a_rollback(
    host: Host,
) -> None:
    _ = _good_then_bad(host)
    host.shim(
        "python3",
        'if [[ $* == *post-gate.json* ]]; then kill -KILL $PPID; exit 0; fi\nexec "$real" "$@"',
    )
    assert host.install("--delivers", "none").returncode == -9
    (host.root / "b/python3").unlink()
    third = host.publish({_PLAN: _contract(_LIVE)})
    hosts_only = host.install("--host", "agy", "--skip-cli", "--delivers", _PLAN)
    assert hosts_only.returncode == 0, hosts_only.stderr
    host.shim("agy", 'if [[ $* == "plugin install"* ]]; then exit 3; fi')

    done = host.install("--host", "agy", "--delivers", _PLAN)

    assert done.returncode != 0
    assert host.installed() == third
    assert "rolled back" not in done.stderr
    assert "the command is still on this build" in done.stderr


def test_failed_restore_with_nothing_refused_blames_no_refused_build(
    host: Host,
) -> None:
    first = host.publish({_PLAN: _contract(_LIVE)})
    assert host.install("--delivers", _PLAN).returncode == 0
    second = host.publish({"note.txt": "x\n"})
    host.shim("ln", f'if [[ $* == *"/{first}/"* ]]; then exit 1; fi\nexec "$real" "$@"')
    host.shim("agy", 'if [[ $* == "plugin install"* ]]; then exit 3; fi')

    done = host.install("--host", "agy", "--delivers", _PLAN)

    assert done.returncode != 0
    assert host.installed() == second
    assert "refused build" not in done.stderr
    assert "could not restore the earlier command" in done.stderr


def test_command_only_install_keeps_the_killed_host_unproven(host: Host) -> None:
    _ = host.publish({_PLAN: _contract(_LIVE)})
    assert host.install("--delivers", _PLAN).returncode == 0
    killed = host.publish({"note.txt": "x\n"})
    host.shim("agy", _KILL_AT_AGY)
    assert host.install("--host", "agy", "--delivers", _PLAN).returncode == -9
    host.shim("agy", "exit 0")

    assert host.install("--delivers", _PLAN).returncode == 0

    again = host.install("--delivers", _PLAN)
    assert f"install of {killed} did not finish" in again.stderr
    assert host.install("--host", "agy", "--delivers", _PLAN).returncode == 0
    assert "did not finish" not in host.install("--delivers", _PLAN).stderr


def test_marker_entry_for_a_missing_host_is_dropped_once(host: Host) -> None:
    _ = host.publish({_PLAN: _contract(_LIVE)})
    assert host.install("--delivers", _PLAN).returncode == 0
    _ = _unfinished(host).write_text(f"{'0' * 40} nosuchhost\n", encoding="utf-8")
    # A refused install restores the marker, so only the drop can remove the entry.
    _ = host.publish({_PLAN: _contract(_BAD_LIVE)})

    first = host.install("--delivers", "none")

    assert "nosuchhost is not installed, so its entry is dropped" in first.stderr
    assert "nosuchhost" not in host.install("--delivers", "none").stderr


def test_marker_line_without_an_item_means_the_command(host: Host) -> None:
    _ = host.publish({_PLAN: _contract(_LIVE)})
    assert host.install("--delivers", _PLAN).returncode == 0
    _ = _unfinished(host).write_text("0" * 40 + "\n", encoding="utf-8")

    hosts_only = host.install("--host", "agy", "--skip-cli", "--delivers", _PLAN)

    assert "command may be unproven" in hosts_only.stderr
    assert _unfinished(host).exists()
    assert host.install("--delivers", _PLAN).returncode == 0
    assert not _unfinished(host).exists()

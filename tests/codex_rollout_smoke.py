"""Replay a Codex plugin rollout against a private Herdr server and loopback model."""

from __future__ import annotations

import argparse
import json
import os
import shlex
import shutil
import subprocess
import threading
import time
import tomllib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING, override

if TYPE_CHECKING:
    from collections.abc import Callable

ROOT = Path(__file__).resolve().parents[1]
REASON = "plugin contents changed; hook approval required"


class Model(BaseHTTPRequestHandler):
    @override
    def do_POST(self) -> None:
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        users = [item for item in request["input"] if item.get("role") == "user"]
        label = users[-1]["content"][0]["text"].splitlines()[0]
        item = {
            "id": "msg_smoke",
            "type": "message",
            "role": "assistant",
            "status": "completed",
            "content": [
                {"type": "output_text", "text": f"receipt-{label}", "annotations": []}
            ],
        }
        receipt = {"id": "resp_smoke", "object": "response", "output": []}
        events = [
            {"type": "response.created", "response": receipt},
            {
                "type": "response.output_item.added",
                "item": dict(item, content=[], status="in_progress"),
                "output_index": 0,
            },
            {"type": "response.output_item.done", "item": item, "output_index": 0},
            {
                "type": "response.completed",
                "response": dict(receipt, output=[item], status="completed"),
            },
        ]
        payload = "".join(f"data: {json.dumps(event)}\n\n" for event in events).encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


def wait_for(check: Callable[[], bool], label: str) -> None:
    deadline = time.monotonic() + 25
    while time.monotonic() < deadline:
        if check():
            return
        time.sleep(0.15)
    raise RuntimeError(f"Timed out waiting for {label}")


class Smoke:
    def __init__(self, root: Path, codex: Path, herdr: str, port: int) -> None:
        self.root = root
        self.herdr = herdr
        self.work = root / "work"
        self.codex = root / "codex"
        self.clone = root / "clone"
        self.state = root / "state" / "agent-ops"
        self.socket = root / "herdr.sock"
        bin_dir = root / "bin"
        for folder in (
            self.work,
            root / "home",
            root / "home" / ".codex",
            self.codex,
            bin_dir,
        ):
            folder.mkdir()
        launcher = bin_dir / "codex"
        launcher.write_text(
            '#!/bin/sh\nexport CODEX_HOME="${CODEX_HOME:-$SMOKE_CODEX_HOME}"\n'
            f'exec {shlex.quote(str(codex))} "$@"\n',
            encoding="utf-8",
        )
        launcher.chmod(0o755)
        (bin_dir / "herdr").symlink_to(herdr)
        self.env = {
            "PATH": f"{bin_dir}{os.pathsep}{os.defpath}",
            "HOME": str(root / "home"),
            "SMOKE_CODEX_HOME": str(self.codex),
            "XDG_DATA_HOME": str(root / "data"),
            "XDG_CONFIG_HOME": str(root / "config"),
            "XDG_STATE_HOME": str(root / "state"),
            "XDG_CACHE_HOME": str(root / "cache"),
            "HERDR_SOCKET_PATH": str(self.socket),
            "AGENT_RUNS_BIN_DIR": str(bin_dir),
            "TERM": "xterm-256color",
            "SHELL": "/bin/bash",
        }
        self.install_env = {**self.env, "AOPS_SKIP_INSTALL_GATES": "1"}
        self.config = self.codex / "config.toml"
        self.config.write_text(
            f"""
model = "rollout-smoke"
model_provider = "smoke"
analytics.enabled = false
[model_providers.smoke]
name = "Loopback smoke model"
base_url = "http://127.0.0.1:{port}/v1"
wire_api = "responses"
[projects."{self.work}"]
trust_level = "trusted"
""",
            encoding="utf-8",
        )

    def run(self, *argv: str | Path, cwd: Path | None = None) -> str:
        result = subprocess.run(
            argv,
            cwd=cwd or self.work,
            env=self.install_env if argv[0] == self.clone / "install.sh" else self.env,
            check=False,
            text=True,
            stdout=subprocess.PIPE,
            timeout=40,
        )
        if result.returncode:
            raise RuntimeError(f"{argv} exited {result.returncode}\n{result.stdout}")
        return result.stdout

    def install(self, revision: str) -> None:
        self.run("git", "checkout", "--quiet", "--detach", revision, cwd=self.clone)
        print(self.run(self.clone / "install.sh", "codex", cwd=self.clone), flush=True)

    def screen(self, pane: str) -> str:
        return self.run(
            "herdr",
            "pane",
            "read",
            pane,
            "--source",
            "recent-unwrapped",
            "--lines",
            "120",
        )

    def wait_screen(self, pane: str, text: str, *, settled: bool = False) -> str:
        screen = ""

        def ready() -> bool:
            nonlocal screen
            screen = self.screen(pane)
            return text in screen and (not settled or "esc to interrupt" not in screen)

        try:
            wait_for(ready, text)
        except RuntimeError as exc:
            raise RuntimeError(f"{exc}\n{screen}") from exc
        return screen

    def new_pane(self) -> str:
        return json.loads(
            self.run(
                "herdr",
                "tab",
                "create",
                "--workspace",
                self.workspace,
                "--cwd",
                self.work,
                "--label",
                "fresh",
                "--no-focus",
            )
        )["result"]["root_pane"]["pane_id"]

    def launch(self, pane: str, *args: str) -> None:
        command = shlex.join(
            (
                "codex",
                "--no-daemon",
                "-m",
                "rollout-smoke",
                "-c",
                'model_reasoning_effort="high"',
                "-a",
                "never",
                *args,
            )
        )
        self.run("herdr", "pane", "run", pane, command)

    def submit(self, pane: str, message: str) -> None:
        self.run("herdr", "pane", "send-text", pane, message)
        self.wait_screen(pane, f"\u203a {message}")
        self.run("herdr", "pane", "send-keys", pane, "enter")
        time.sleep(0.3)
        visible = self.run(
            "herdr", "pane", "read", pane, "--source", "visible", "--lines", "8"
        )
        if any(line.strip() == f"\u203a {message}" for line in visible.splitlines()):
            self.run("herdr", "pane", "send-keys", pane, "enter")

    def hook_state(self, session: str) -> tuple[float, int]:
        path = self.state / "sessions" / f"{session}.json"
        row = json.loads(path.read_text(encoding="utf-8"))
        return row["last_owner_prompt"], row["turns_without_tool"]

    def sessions(self) -> set[str]:
        return {path.stem for path in (self.state / "sessions").glob("*.json")}

    def trust(self) -> tuple[object, dict[str, bytes]]:
        config = tomllib.loads(self.config.read_text(encoding="utf-8"))
        trust = {
            path.name: path.read_bytes()
            for path in (self.codex / ".hook-trust").iterdir()
        }
        return config["hooks"]["state"], trust

    def incidents(self) -> list[dict[str, object]]:
        cli = ROOT / "plugin/scripts/agent-ops"
        self.run(cli, "codex-hook-incidents")
        return json.loads(
            self.run(cli, "brief", "list", "--division", "oversee", "--json")
        )["briefs"]

    def verify_skills(self) -> None:
        result = json.loads(
            self.run(
                "python3",
                "-IB",
                "-c",
                """
import json
import sys
sys.path.insert(0, sys.argv[1])
from agent_ops.codex_app_server import CodexAppServer
from agent_ops.jsontypes import JsonObject
with CodexAppServer() as server:
    print(json.dumps(server.request("skills/list", JsonObject(cwds=[sys.argv[2]]))))
""",
                ROOT / "plugin/scripts",
                self.work,
            )
        )
        skills = [
            skill["name"]
            for row in result["data"]
            for skill in row["skills"]
            if "/agent-practice-ops-local-skills-" in skill["path"]
        ]
        assert set(skills) == {
            f"agent-ops:{path.parent.name}"
            for path in (self.clone / "plugin/skills").glob("*/SKILL.md")
        }

    def cache_roots(self) -> dict[Path, tuple[int, bytes]]:
        return {
            path.parent.parent: (path.stat().st_ino, path.read_bytes())
            for path in self.codex.glob(
                "plugins/cache/*/agent-ops/*/.codex-plugin/plugin.json"
            )
        }

    def run_turn(self, pane: str, session: str, message: str) -> None:
        before = self.hook_state(session)
        self.submit(pane, message)
        assert REASON not in self.wait_screen(pane, f"receipt-{message}", settled=True)
        wait_for(lambda: self.hook_state(session)[0] > before[0], "prompt hook receipt")
        assert self.hook_state(session)[1] == 1

    def commit_fixture(self, file: Path, text: str) -> str:
        file.write_text(text, encoding="utf-8")
        self.run("git", "add", str(file), cwd=self.clone)
        self.run(
            "git",
            "-c",
            "user.name=Smoke",
            "-c",
            "user.email=smoke@example.invalid",
            "commit",
            "-m",
            "Change smoke fixture",
            cwd=self.clone,
        )
        return self.run("git", "rev-parse", "HEAD", cwd=self.clone).strip()

    def verify_versions(
        self, candidate: str, pane: str, session: str, fresh: str
    ) -> None:
        installer = self.clone / "install.sh"
        original = self.cache_roots()
        config = self.config.read_bytes()
        readme = self.clone / "plugin/tests/fixtures/codex-stop.json"
        unrelated = self.commit_fixture(
            readme, readme.read_text(encoding="utf-8") + "\n"
        )
        self.install(unrelated)
        assert self.cache_roots() == original
        assert self.config.read_bytes() == config
        self.run_turn(pane, session, "after-identical-install")

        declaration = self.clone / "plugin/hooks/codex/hooks.json"
        changed = json.loads(declaration.read_bytes())
        changed["hooks"]["Stop"][0]["hooks"][0]["timeout"] = 11
        revised = self.commit_fixture(declaration, json.dumps(changed))
        self.install(revised)
        retained = self.cache_roots()
        (new_root,) = retained.keys() - original.keys()
        assert all(retained[root] == value for root, value in original.items())
        self.run_turn(pane, session, "after-changed-hook")

        self.submit(fresh, "/exit")
        self.wait_screen(fresh, "codex resume ")
        previous = self.sessions()
        self.launch(fresh, "after-changed-fresh")
        assert REASON not in self.wait_screen(
            fresh, "receipt-after-changed-fresh", settled=True
        )
        (changed_session,) = self.sessions() - previous
        assert self.hook_state(changed_session)[1] == 1
        assert json.loads((new_root / "hooks/codex/hooks.json").read_bytes()) == changed

        plugins = tomllib.loads(config.decode())["plugins"]
        (old_cache,) = (
            root
            for root in original
            if "-skills-" not in str(root)
            and plugins[f"agent-ops@{root.parents[1].name}"]["enabled"]
        )
        source_file = old_cache / "hooks/codex/hooks.json"
        original_hooks = source_file.read_bytes()
        current_config = self.config.read_bytes()
        source_file.write_bytes(original_hooks + b"\n")
        try:
            failed = subprocess.run(
                [installer, "codex", candidate],
                env=self.install_env,
                cwd=self.clone,
                capture_output=True,
                text=True,
                check=False,
                timeout=30,
            )
            assert failed.returncode != 0
            assert "differs from the committed runtime" in failed.stderr
            assert self.config.read_bytes() == current_config
        finally:
            source_file.write_bytes(original_hooks)
        self.run(installer, "codex", candidate)
        assert self.cache_roots() == retained
        self.run_turn(fresh, changed_session, "after-rollback-open")
        self.submit(fresh, "/exit")
        self.wait_screen(fresh, f"codex resume {changed_session}")
        fresh = self.new_pane()
        self.launch(fresh, "resume", changed_session)
        self.wait_screen(fresh, "receipt-after-rollback-open")
        self.run_turn(fresh, changed_session, "after-rollback-resume")
        self.run("git", "checkout", "--quiet", "--detach", candidate, cwd=self.clone)
        marketplace = self.clone / ".agents/plugins/marketplace.json"
        listing = json.loads(marketplace.read_bytes())
        listing["interface"]["displayName"] = "Agent Practice Ops smoke metadata"
        self.install(self.commit_fixture(marketplace, json.dumps(listing)))
        assert len(self.cache_roots().keys() - retained.keys()) == 2
        self.run_turn(pane, session, "after-marketplace-change")
        print(
            "Identical install kept cache inodes. Changed hooks and rollback kept old and new TUIs working."
        )

    def verify(
        self, previous: str, candidate: str, expect_stale: bool, *, versions: bool
    ) -> None:
        self.run("git", "clone", "--shared", "--quiet", ROOT, self.clone)
        self.install(previous)
        desk = json.loads(
            self.run(
                "herdr",
                "workspace",
                "create",
                "--cwd",
                self.work,
                "--label",
                "oversee",
                "--no-focus",
            )
        )["result"]
        self.workspace = desk["workspace"]["workspace_id"]
        pane = desk["root_pane"]["pane_id"]
        self.launch(pane, "before-install")
        assert REASON not in self.wait_screen(
            pane, "receipt-before-install", settled=True
        )
        (session,) = self.sessions()
        before = self.hook_state(session)
        assert before[1] == 1
        assert self.incidents() == []

        original = self.cache_roots()
        self.install(candidate)
        if versions:
            self.verify_skills()
        if not expect_stale:
            assert all(
                self.cache_roots().get(path) == value
                for path, value in original.items()
            )
        trust = self.trust()
        self.submit(pane, "after-install")
        after = self.wait_screen(pane, "receipt-after-install", settled=True)
        if expect_stale:
            assert after.count(REASON) == 2, after
            assert self.hook_state(session) == before
            (incident,) = self.incidents()
            assert pane in str(incident["title"])
            generation = self.run("git", "rev-parse", "HEAD", cwd=self.clone).strip()
            assert generation in str(incident["summary"])
            assert self.incidents() == [incident]
            self.submit(pane, "/hooks")
            self.wait_screen(pane, "enter details · esc close")
            self.run("herdr", "pane", "send-keys", pane, "esc")
            self.wait_screen(pane, "Ask Codex to do anything")
            self.submit(pane, "after-hooks-menu")
            repeated = self.wait_screen(pane, "receipt-after-hooks-menu", settled=True)
            assert repeated.count(REASON) == 4, repeated
            assert self.hook_state(session) == before
            assert self.incidents() == [incident]
            print(
                "Existing session reproduced the exact error. Two failures filed one brief."
            )
        else:
            assert REASON not in after, after
            assert self.hook_state(session)[0] > before[0]
            assert self.hook_state(session)[1] == 1
            assert self.incidents() == []
            print("Existing session ran both hooks after the rollout.")

        if versions:
            self.run(
                "herdr",
                "pane",
                "report-agent-session",
                pane,
                "--source",
                "herdr:codex",
                "--agent",
                "codex",
                "--agent-session-id",
                session,
                "--session-start-source",
                "startup",
            )
            self.run(
                "herdr", "agent", "wait", pane, "--until", "idle", "--timeout", "4000"
            )
            resume = self.run(
                ROOT / "plugin/scripts/agent-ops",
                "codex-hook-incidents",
                "--resume-pane",
                pane,
            )
            assert "--check-resume" in resume
            assert "--no-daemon -m rollout-smoke" in resume
            assert 'model_reasoning_effort="high"' in resume
            assert resume.rstrip().endswith(f"resume {session}")
        self.submit(pane, "/exit")
        self.wait_screen(pane, f"codex resume {session}")
        self.run(
            "codex", "queue", "--thread", session, "--message", "queued-before-resume"
        )
        pane = self.new_pane()
        self.launch(pane, "resume", session)
        resumed = self.wait_screen(pane, "receipt-queued-before-resume", settled=True)
        assert all(
            f"receipt-{turn}" in resumed for turn in ("before-install", "after-install")
        )
        assert REASON not in resumed, resumed
        previous_prompt, _ = self.hook_state(session)
        self.submit(pane, "after-resume")
        assert REASON not in self.wait_screen(
            pane, "receipt-after-resume", settled=True
        )
        wait_for(
            lambda: (
                self.hook_state(session)[0] > previous_prompt
                and self.hook_state(session)[1] == 1
            ),
            "both hooks to record the resumed turn",
        )
        assert len(self.incidents()) == int(expect_stale)
        assert self.trust() == trust
        print(
            "Resume preserved the transcript and delivered the durable queue with both hooks."
        )

        fresh = self.new_pane()
        self.launch(fresh, "fresh-after-install")
        assert REASON not in self.wait_screen(
            fresh, "receipt-fresh-after-install", settled=True
        )
        (fresh_session,) = self.sessions() - {session}
        assert self.hook_state(fresh_session)[1] == 1
        assert len(self.incidents()) == int(expect_stale)
        assert self.trust() == trust
        print(
            "Fresh session ran both hooks. Recovery and startup left hook trust unchanged."
        )
        if versions:
            self.verify_versions(candidate, pane, session, fresh)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("previous", help="previous committed revision")
    parser.add_argument("candidate", help="candidate committed revision")
    parser.add_argument("--expect", choices=("stale", "clean"), default="stale")
    parser.add_argument("--exercise-versions", action="store_true")
    parser.add_argument("--codex", type=Path, default=Path("/usr/bin/codex"))
    args = parser.parse_args()
    revisions = [
        subprocess.check_output(
            ["git", "rev-parse", "--verify", f"{ref}^{{commit}}"], cwd=ROOT, text=True
        ).strip()
        for ref in (args.previous, args.candidate)
    ]
    herdr = shutil.which("herdr")
    if herdr is None or not args.codex.is_file():
        parser.error("Install Herdr and point --codex at the native Codex executable.")
    scratch = os.environ.get("BUILD_SCRATCH_ROOT", "")
    with (
        TemporaryDirectory(
            prefix="ao-smoke.",
            dir=scratch if Path(scratch).is_dir() and scratch else None,
        ) as folder,
        ThreadingHTTPServer(("127.0.0.1", 0), Model) as model,
    ):
        thread = threading.Thread(target=model.serve_forever, daemon=True)
        thread.start()
        smoke = Smoke(Path(folder), args.codex.absolute(), herdr, model.server_port)
        server = subprocess.Popen([herdr, "server"], env=smoke.env, cwd=smoke.work)
        try:
            wait_for(smoke.socket.is_socket, "the private Herdr server")
            smoke.verify(
                *revisions, args.expect == "stale", versions=args.exercise_versions
            )
        finally:
            server.terminate()
            server.wait(timeout=10)
            model.shutdown()
            thread.join(timeout=5)


if __name__ == "__main__":
    main()

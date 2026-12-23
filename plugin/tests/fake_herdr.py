#!/usr/bin/env python3
"""A fake ``herdr`` for one desk: a script for child processes, a call for this one."""

from __future__ import annotations

import json
import os
import shutil
import stat
import sys
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    import pytest
    from agent_ops.commands import CommandResult
    from agent_ops.jsontypes import JsonObject


def fake(root: Path, args: list[str], caller: int) -> tuple[int, str]:
    """Answer one call with its exit code and stdout; ``caller`` dies on a kill turn."""
    with (root / "calls.jsonl").open("a", encoding="utf-8") as log:
        log.write(json.dumps(args) + "\n")
    state = root / "desk.json"
    desk = json.loads(state.read_text(encoding="utf-8"))
    screen = desk.pop("screen")
    recent = desk.pop("recent", screen)
    if args[:2] == ["agent", "read"]:
        return _read(state, args, desk, screen, recent)
    ws = {"workspace_id": "wTT", "label": "oversee"}
    out = {
        ("agent", "list"): {"agents": [desk]},
        ("agent", "get"): {"agent": desk},
        ("workspace", "get"): {"workspace": ws},
        ("workspace", "list"): {"workspaces": [ws]},
    }
    if tuple(args[:2]) in out:
        return 0, json.dumps({"result": out[tuple(args[:2])]}) + "\n"
    if args[:2] != ["agent", "prompt"]:
        return 1, ""
    desk["screen"] = screen
    return _prompt(state, args[3], desk, caller), ""


def _read(
    state: Path, args: list[str], desk: JsonObject, screen: str, recent: str
) -> tuple[int, str]:
    if "recent" in args:
        return (1, "") if desk.get("no_recent") else (0, recent)
    screens = desk.get("screens")
    if not isinstance(screens, list) or not screens:
        return 0, screen
    shown = str(screens.pop(0))
    kept = json.loads(state.read_text(encoding="utf-8"))["screen"]
    state.write_text(json.dumps(desk | {"screen": kept}), encoding="utf-8")
    return 0, shown


def _prompt(state: Path, text: str, desk: JsonObject, caller: int) -> int:
    turn = desk.get("turn", "finished")
    if turn in ("timeout", "missing"):
        return 124 if turn == "timeout" else 127
    if turn == "kill":
        os.kill(caller, 9)
    if turn == "working-unsent":
        desk["agent_status"], turn = "working", "unsent"
    if turn == "working":
        desk["agent_status"] = "working"
    if turn == "finished":
        seq = desk.get("completion_seq", 0)
        desk["completion_seq"] = (seq if isinstance(seq, int) else 0) + 1
    if turn == "history":
        desk["screen"] = "\u276f " + text + "\n\u276f \n"
    if turn == "unsent":
        desk["screen"] = "\u276f " + text + "\n"
    state.write_text(json.dumps(desk), encoding="utf-8")
    return 0


def install(bindir: Path, mp: pytest.MonkeyPatch) -> None:
    """Put this script on ``PATH`` and answer this process's calls without starting it."""
    from agent_ops import commands

    tool = bindir / "herdr"
    _ = shutil.copyfile(__file__, tool)
    tool.chmod(tool.stat().st_mode | stat.S_IXUSR)
    mp.setenv("PATH", f"{bindir}{os.pathsep}{os.environ['PATH']}")
    run = commands._run_in_group

    def answer(
        argv: Sequence[str],
        *,
        text: bool,
        timeout: float,
        cwd: Path | None,
        env: Mapping[str, str] | None,
    ) -> CommandResult:
        environ = os.environ if env is None else env
        found = shutil.which("herdr", path=environ.get("PATH", ""))
        if argv[0] != "herdr" or found != str(tool):
            return run(argv, text=text, timeout=timeout, cwd=cwd, env=env)
        root = Path(environ["FAKE_HERDR"])
        code, out = fake(root, list(argv[1:]), os.getpid())
        if text:
            return commands.CommandResult(code, out)
        return commands.CommandResult(code, "", "", out.encode())

    mp.setattr(commands, "_run_in_group", answer)


if __name__ == "__main__":
    code, out = fake(Path(os.environ["FAKE_HERDR"]), sys.argv[1:], os.getppid())
    sys.stdout.write(out)
    sys.exit(code)

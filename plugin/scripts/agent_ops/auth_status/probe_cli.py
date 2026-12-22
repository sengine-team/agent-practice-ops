"""Codex and Claude status commands and the helpers the sign-in probe shares.

Standard library only. ``matrix`` puts this source ahead of ``probe``'s in the
remote ``python3 -c`` command, so everything here must run on its own.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

TIMEOUT = 10


class Obj(dict[str, object]):
    """Each decoded JSON object, so ``isinstance`` narrows it."""


Fields = dict[str, object]


def run_quiet(args: Sequence[str]) -> subprocess.CompletedProcess[str] | None:
    try:
        return subprocess.run(
            list(args),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=TIMEOUT,
            check=False,
        )
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return None


def loads_obj(text: str) -> Obj | None:
    try:
        raw: object = json.loads(text, object_pairs_hook=Obj)
    except ValueError:
        return None
    return raw if isinstance(raw, Obj) else None


def read_json(path: Path) -> Obj | None:
    try:
        return loads_obj(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError):
        return None


def plain(value: object) -> str | int | float | None:
    if isinstance(value, bool):
        return None
    return value if isinstance(value, str | int | float) else None


def codex() -> Fields:
    """``codex login status`` reduced to a fixed word."""
    if shutil.which("codex") is None:
        return {"codex": "absent"}
    done = run_quiet(["codex", "login", "status"])
    if done is None:
        return {"codex": "error"}
    text = (done.stdout + done.stderr).lower()
    if "not logged in" in text:
        return {"codex": "logged_out"}
    if done.returncode == 0 and "logged in" in text:
        return {"codex": "logged_in"}
    return {"codex": "error"}


def claude() -> Fields:
    """``claude auth status --json`` reduced to logged-in and its login expiry."""
    if shutil.which("claude") is None:
        return {"claude": "absent"}
    done = run_quiet(["claude", "auth", "status", "--json"])
    raw = None if done is None else loads_obj(done.stdout)
    logged = None if raw is None else raw.get("loggedIn")
    if raw is None or not isinstance(logged, bool):
        return {"claude": "error"}
    return {
        "claude": "logged_in" if logged else "logged_out",
        "claude_expires": plain(raw.get("loginExpiresAt")),
    }

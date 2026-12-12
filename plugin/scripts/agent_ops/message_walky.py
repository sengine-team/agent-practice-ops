from __future__ import annotations

import json
import os
import shutil
import subprocess
from typing import TYPE_CHECKING

from agent_ops.commands import (
    COMMAND_SECONDS,
    COMMAND_TIMEOUT,
    NOT_FOUND,
    TIMED_OUT,
    CommandResult,
    make_runner,
)
from agent_ops.jsontypes import JsonObject, is_list, loads_object

if TYPE_CHECKING:
    from collections.abc import Sequence

    from agent_ops.commands import Runner


def collie_available() -> bool:
    return shutil.which("collie") is not None


def collie_runner() -> Runner:
    return make_runner("collie")


def who_rows(collie: Runner) -> list[JsonObject]:
    reply = collie(["walky", "who", "--all", "--json"])
    if reply.returncode != 0:
        return []
    return _rows_from_payload(reply.stdout)


def match_rows(rows: Sequence[JsonObject], target: str) -> list[JsonObject]:
    wanted = target.strip()
    found: list[JsonObject] = []
    seen: set[str] = set()
    for row in rows:
        if not _row_matches(row, wanted):
            continue
        key = _row_key(row)
        if key in seen:
            continue
        seen.add(key)
        found.append(row)
    return found


def walky_is_oversee(row: JsonObject) -> bool:
    name = _text(row.get("name"))
    if _is_oversee_name(name):
        return True
    space = row.get("space")
    if isinstance(space, JsonObject):
        return (
            _text(space.get("key")) == "oversee"
            or _text(space.get("label")) == "oversee"
        )
    return _text(space) == "oversee"


def send_walky(address: str, subject: str, body: str) -> CommandResult:
    args = ["walky", "send", address, "--subject", subject]
    return _run_with_stdin("collie", args, body)


def row_address(row: JsonObject) -> str:
    return _text(row.get("address"))


def row_name(row: JsonObject) -> str:
    return _text(row.get("name"))


def _rows_from_payload(text: str) -> list[JsonObject]:
    raw: object
    try:
        raw = json.loads(text, object_pairs_hook=JsonObject)
    except ValueError:
        raw = loads_object(text)
    if is_list(raw):
        return [row for row in raw if isinstance(row, JsonObject)]
    if not isinstance(raw, JsonObject):
        return []
    for key in ("agents", "peers", "sessions", "targets", "rows"):
        value = raw.get(key)
        if is_list(value):
            return [row for row in value if isinstance(row, JsonObject)]
    result = raw.get("result")
    if isinstance(result, JsonObject) or is_list(result):
        return _rows_from_payload(json.dumps(result))
    return []


def pane_from_address(address: str) -> str:
    if "/" not in address:
        return ""
    rest = address.split("/", 1)[1]
    return rest.split("#", 1)[0].strip()


def _row_matches(row: JsonObject, target: str) -> bool:
    name = _text(row.get("name"))
    address = _text(row.get("address"))
    pane = _text(row.get("pane_id")) or pane_from_address(address)
    label = _text(row.get("label"))
    bare = address.split("#", 1)[0]
    if target in {name, address, label, bare}:
        return True
    return bool(pane) and target == pane


def _row_key(row: JsonObject) -> str:
    return row_address(row) or row_name(row) or _text(row.get("pane_id"))


def _is_oversee_name(name: str) -> bool:
    lowered = name.strip().lower()
    return lowered == "oversee" or lowered.startswith("oversee-")


def _text(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def _stop_timed_out(process: subprocess.Popen[str]) -> None:
    process.kill()
    try:
        _ = process.communicate()
    except OSError:
        return


def _run_with_stdin(program: str, args: Sequence[str], stdin: str) -> CommandResult:
    timeout = min(COMMAND_SECONDS, COMMAND_TIMEOUT.get())
    try:
        process = subprocess.Popen(
            [program, *args],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=os.environ,
        )
    except OSError as exc:
        missing = isinstance(exc, FileNotFoundError)
        detail = f"{program}: not found on PATH" if missing else f"{program}: {exc}"
        return CommandResult(NOT_FOUND, "", detail)
    try:
        stdout, stderr = process.communicate(stdin, timeout=timeout)
    except subprocess.TimeoutExpired:
        _stop_timed_out(process)
        return CommandResult(TIMED_OUT, "", f"{program}: no answer in {timeout}s")
    except OSError as exc:
        detail = f"{program}: {exc}"
        return CommandResult(NOT_FOUND, "", detail)
    code = process.returncode
    if code is None:
        return CommandResult(NOT_FOUND, stdout, stderr)
    return CommandResult(code, stdout, stderr)

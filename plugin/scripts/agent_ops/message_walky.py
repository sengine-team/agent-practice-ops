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
from agent_ops.jsontypes import JsonObject, is_list

if TYPE_CHECKING:
    from collections.abc import Sequence

    from agent_ops.commands import Runner


def collie_available() -> bool:
    return shutil.which("collie") is not None


def collie_runner() -> Runner:
    return make_runner("collie")


def who_rows(collie: Runner) -> list[JsonObject]:
    return _rows_from_payload(_who(collie))


def _who(collie: Runner) -> object:
    reply = collie(["walky", "who", "--all", "--json"])
    if reply.returncode != 0:
        return None
    try:
        return json.loads(reply.stdout, object_pairs_hook=JsonObject)
    except ValueError:
        return None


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
    if is_oversee_name(name):
        return True
    space = row.get("space")
    if isinstance(space, JsonObject):
        return (
            _text(space.get("key")) == "oversee"
            or _text(space.get("label")) == "oversee"
        )
    return _text(space) == "oversee"


def who_self(collie: Runner) -> str:
    payload = _who(collie)
    return _text(payload.get("self")) if isinstance(payload, JsonObject) else ""


def send_walky(
    address: str, subject: str, body: str, *, outside: bool = False
) -> CommandResult:
    args = ["walky", "send", address, "--subject", subject]
    if outside:
        args.append("--outside")
    return _run_with_stdin("collie", args, body)


def row_address(row: JsonObject) -> str:
    return _text(row.get("address"))


def row_name(row: JsonObject) -> str:
    return _text(row.get("name"))


def _rows_from_payload(raw: object) -> list[JsonObject]:
    if is_list(raw):
        return [row for row in raw if isinstance(row, JsonObject)]
    if isinstance(raw, JsonObject):
        for key in ("agents", "peers", "sessions", "targets", "rows"):
            if is_list(val := raw.get(key)):
                return _rows_from_payload(val)
        return _rows_from_payload(raw.get("result"))
    return []


def pane_from_address(address: str) -> str:
    return address.split("/", 1)[1].split("#", 1)[0].strip() if "/" in address else ""


def _row_matches(row: JsonObject, target: str) -> bool:
    name, addr, label = (
        _text(row.get("name")),
        _text(row.get("address")),
        _text(row.get("label")),
    )
    pane = _text(row.get("pane_id")) or pane_from_address(addr)
    return target in {name, addr, label, addr.split("#", 1)[0]} or (
        bool(pane) and target == pane
    )


def _row_key(row: JsonObject) -> str:
    return row_address(row) or row_name(row) or _text(row.get("pane_id"))


def is_oversee_name(name: str) -> bool:
    low = name.strip().lower()
    return low == "oversee" or low.startswith("oversee-")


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
    pipe = subprocess.PIPE
    try:
        proc = subprocess.Popen(
            [program, *args],
            stdin=pipe,
            stdout=pipe,
            stderr=pipe,
            text=True,
            env=os.environ,
        )
    except OSError as exc:
        msg = (
            f"{program}: not found on PATH"
            if isinstance(exc, FileNotFoundError)
            else f"{program}: {exc}"
        )
        return CommandResult(NOT_FOUND, "", msg)
    try:
        stdout, stderr = proc.communicate(stdin, timeout=timeout)
    except subprocess.TimeoutExpired:
        _stop_timed_out(proc)
        return CommandResult(TIMED_OUT, "", f"{program}: no answer in {timeout}s")
    except OSError as exc:
        return CommandResult(NOT_FOUND, "", f"{program}: {exc}")
    return CommandResult(
        NOT_FOUND if proc.returncode is None else proc.returncode, stdout, stderr
    )

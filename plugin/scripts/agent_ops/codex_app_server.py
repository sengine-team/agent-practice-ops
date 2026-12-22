"""``codex app-server`` over stdio: one JSON-RPC request at a time, with a time limit."""

from __future__ import annotations

import json
import os
import select
import subprocess
import time
from pathlib import Path
from typing import TYPE_CHECKING, Self, final

from agent_ops.jsontypes import JsonObject, is_list, loads_object

if TYPE_CHECKING:
    from collections.abc import Sequence
    from types import TracebackType

    from agent_ops.codex_hook_trust import AppServer

ANSWER_SECONDS = 30.0
STOP_SECONDS = 2.0


class AppServerError(RuntimeError):
    """Codex's app-server did not answer, or answered with an error."""


def _user_config(layer: object) -> Path | None:
    source = layer.get("name") if isinstance(layer, JsonObject) else None
    if not isinstance(source, JsonObject) or source.get("type") != "user":
        return None
    file = source.get("file")
    if isinstance(file, str) and Path(file).is_absolute():
        return Path(file)
    return None


def app_server_home(server: AppServer) -> Path:
    """Resolve the user config directory, including account-selecting launchers."""
    if explicit := os.environ.get("CODEX_HOME"):
        return Path(explicit).resolve()
    layers = server.request("config/read", JsonObject(includeLayers=True)).get("layers")
    for layer in layers if is_list(layers) else ():
        if config := _user_config(layer):
            return config.parent.resolve()
    raise AppServerError("Codex did not identify its user config directory")


@final
class CodexAppServer:
    """``codex app-server`` over stdio, one request at a time."""

    def __init__(
        self,
        program: str = "codex",
        seconds: float = ANSWER_SECONDS,
        *,
        overrides: Sequence[str] = (),
    ) -> None:
        self._argv = [program, "app-server"]
        self._argv.extend(arg for override in overrides for arg in ("-c", override))
        self._seconds = seconds
        self._proc: subprocess.Popen[bytes] | None = None
        self._buf = b""
        self._next_id = 0

    def __enter__(self) -> Self:
        try:
            self._proc = subprocess.Popen(
                self._argv,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
            )
        except OSError as exc:
            raise AppServerError(f"cannot start {' '.join(self._argv)}: {exc}") from exc
        client = JsonObject(name="agent-ops", version="0")
        try:
            _ = self.request("initialize", JsonObject(clientInfo=client))
            self._send(JsonObject(method="initialized"))
        except AppServerError:
            self.close()
            raise
        return self

    def close(self) -> None:
        """Stop the app-server, killing it if it ignores SIGTERM; never raises."""
        proc, self._proc = self._proc, None
        if proc is None:
            return
        for pipe in (proc.stdin, proc.stdout):
            if pipe is not None:
                pipe.close()
        proc.terminate()
        try:
            _ = proc.wait(timeout=STOP_SECONDS)
        except subprocess.TimeoutExpired:
            proc.kill()
            _ = proc.wait()

    def __exit__(
        self,
        _exc_type: type[BaseException] | None,
        _exc: BaseException | None,
        _tb: TracebackType | None,
    ) -> None:
        self.close()

    def _send(self, message: JsonObject) -> None:
        if self._proc is None or self._proc.stdin is None:
            raise AppServerError("codex app-server is not running")
        _ = self._proc.stdin.write(json.dumps(message).encode() + b"\n")
        self._proc.stdin.flush()

    def _line(self, deadline: float) -> bytes:
        if self._proc is None or self._proc.stdout is None:
            raise AppServerError("codex app-server is not running")
        fd = self._proc.stdout.fileno()
        while b"\n" not in self._buf:
            left = deadline - time.monotonic()
            if left <= 0:
                raise AppServerError(
                    f"codex app-server gave no answer in {self._seconds}s"
                )
            if select.select([fd], [], [], left)[0]:
                chunk = os.read(fd, 65536)
                if not chunk:
                    raise AppServerError("codex app-server exited")
                self._buf += chunk
        line, _, self._buf = self._buf.partition(b"\n")
        return line

    def request(self, method: str, params: JsonObject) -> JsonObject:
        """Send ``method`` and return its ``result``; raise on an error answer."""
        self._next_id += 1
        self._send(JsonObject(id=self._next_id, method=method, params=params))
        deadline = time.monotonic() + self._seconds
        while True:
            answer = loads_object(self._line(deadline).decode(errors="replace"))
            if (
                answer is None
                or "method" in answer
                or answer.get("id") != self._next_id
            ):
                continue
            result = answer.get("result")
            if isinstance(result, JsonObject):
                return result
            raise AppServerError(f"{method}: {answer.get('error')}")

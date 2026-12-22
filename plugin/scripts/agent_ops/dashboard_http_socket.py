"""Accept one HTTP request per authenticated local Serve connection."""

from __future__ import annotations

import os
import socket
import stat
import struct
import sys
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from socketserver import UnixStreamServer
from threading import Thread
from typing import TYPE_CHECKING, cast, final, override
from urllib.parse import unquote

if TYPE_CHECKING:
    from collections.abc import Generator

    from agent_ops.dashboard_http_app import Application


@final
class _Request(BaseHTTPRequestHandler):
    @override
    def log_message(self, format: str, *args: object) -> None:
        """Keep request targets and credentials out of the server log."""
        return

    @override
    def send_error(
        self, code: int, message: str | None = None, explain: str | None = None
    ) -> None:
        from agent_ops.dashboard_http_app import SECURITY_HEADERS

        self.close_connection = True
        self.send_response(code)
        self.send_header("Connection", "close")
        self.send_header("Content-Length", "0")
        for key, value in SECURITY_HEADERS:
            self.send_header(key, value)
        self.end_headers()

    def _handle(self) -> None:
        self.close_connection = True
        path, _, query = self.path.partition("?")
        environ: dict[str, object] = {
            "REQUEST_METHOD": self.command,
            "PATH_INFO": unquote(path),
            "QUERY_STRING": query,
            "wsgi.input": self.rfile,
        }
        if (
            not path.startswith("/")
            or self.headers.defects
            or len(self.headers.as_bytes()) > 8192
        ):
            self.send_error(400)
            return
        for name, value in self.headers.items():
            key = name.upper().replace("-", "_")
            if key not in ("CONTENT_TYPE", "CONTENT_LENGTH"):
                key = "HTTP_" + key
            if (
                "_" in name
                or key in environ
                or "\n" in value
                or "\r" in value
                or key == "HTTP_TRANSFER_ENCODING"
            ):
                self.send_error(400)
                return
            if key != "HTTP_AUTHORIZATION":
                environ[key] = value

        def start(status: str, headers: list[tuple[str, str]]) -> None:
            self.send_response(int(status[:3]))
            self.send_header("Connection", "close")
            for name, value in headers:
                self.send_header(name, value)
            self.end_headers()

        for data in cast("_Server", self.server).app(environ, start):
            _ = self.wfile.write(data)

    do_GET = _handle
    do_POST = _handle


def _root_peer(conn: socket.socket) -> bool:
    try:
        if sys.platform == "darwin":
            # struct xucred from <sys/ucred.h>: version, uid, then the groups.
            # Its level is SOL_LOCAL, which is 0.
            raw = conn.getsockopt(0, socket.LOCAL_PEERCRED, 76)
            version, uid = struct.unpack_from("=2I", raw)
            return version == 0 and uid == 0
        _, uid, _ = struct.unpack(
            "3i",
            conn.getsockopt(
                socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i")
            ),
        )
    except (OSError, struct.error):
        return False
    return uid == 0


def _private(path: Path, mode: int) -> bool:
    info = path.lstat()
    return (
        info.st_uid == os.getuid()
        and stat.S_IMODE(info.st_mode) == mode
        and path.resolve() == path
    )


@final
class _Server(UnixStreamServer):
    def __init__(self, path: Path, app: Application) -> None:
        self.app = app
        self.path = path
        super().__init__(str(path), _Request)
        self.identity = path.lstat()

    def intact(self) -> bool:
        try:
            return (
                os.path.samestat(self.identity, self.path.lstat())
                and _private(self.path, 0o600)
                and _private(self.path.parent, 0o700)
            )
        except OSError:
            return False

    @override
    def verify_request(self, request: object, client_address: object) -> bool:
        if not isinstance(request, socket.socket):
            return False
        request.settimeout(5)
        return self.intact() and _root_peer(request)


@contextmanager
def listener(app: Application | None) -> Generator[None]:
    if app is None:
        yield
        return
    runtime = Path(os.environ.get("XDG_RUNTIME_DIR", ""))
    if not runtime.is_absolute() or not _private(runtime, 0o700):
        raise ValueError("Serve requires a private XDG_RUNTIME_DIR")
    folder = runtime / "agent-ops"
    folder.mkdir(mode=0o700, exist_ok=True)
    if not _private(folder, 0o700):
        raise ValueError("Unsafe dashboard socket directory")
    path = folder / "dashboard-serve.sock"
    if path.exists(follow_symlinks=False):
        if not path.is_socket() or not _private(path, 0o600):
            raise ValueError("Unsafe dashboard socket")
        with socket.socket(socket.AF_UNIX) as probe:
            probe.settimeout(1)
            try:
                probe.connect(str(path))
            except ConnectionRefusedError:
                path.unlink()
            else:
                raise ValueError("Dashboard socket already in use")
    with _Server(path, app) as server:
        path.chmod(0o600)
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield
        finally:
            server.shutdown()
            thread.join()
            if server.intact():
                path.unlink()

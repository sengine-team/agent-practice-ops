"""Dashboard v1 read API and static assets on an injected loopback WSGI server."""

from __future__ import annotations

import hmac
import json
import re
import secrets
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol, final

from agent_ops.dashboard_http_routes import parse_filters, route_for

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping
    from pathlib import Path

type Read = Callable[
    [str, str | None, Mapping[str, str], float], dict[str, object] | None
]
type StartResponse = Callable[[str, list[tuple[str, str]]], object]
type Application = Callable[[Mapping[str, object], StartResponse], Iterable[bytes]]

_STATIC = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/dashboard.js": ("dashboard.js", "text/javascript; charset=utf-8"),
    "/dashboard_api.js": ("dashboard_api.js", "text/javascript; charset=utf-8"),
    "/dashboard_render.js": ("dashboard_render.js", "text/javascript; charset=utf-8"),
    "/dashboard.css": ("dashboard.css", "text/css; charset=utf-8"),
}
_SECURITY = (
    ("Cache-Control", "no-store"),
    (
        "Content-Security-Policy",
        "default-src 'none'; script-src 'self'; style-src 'self'; "
        "connect-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'",
    ),
    ("X-Content-Type-Options", "nosniff"),
    ("Referrer-Policy", "no-referrer"),
)
_HOST = re.compile(
    r"[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?(?::[0-9]{1,5})?", re.ASCII
)
_TOKEN = re.compile(r"[A-Za-z0-9_-]{32,128}", re.ASCII)


@dataclass(frozen=True, repr=False)
class Access:
    """Exact HTTP Host values and the dashboard's in-memory bearer."""

    hosts: frozenset[str]
    token: str

    def __post_init__(self) -> None:
        if not self.hosts or not all(_HOST.fullmatch(host) for host in self.hosts):
            raise ValueError("provide exact dashboard Host values")
        if not _TOKEN.fullmatch(self.token):
            raise ValueError(
                "provide a dashboard token with at least 32 URL-safe characters"
            )

    @classmethod
    def generate(cls, hosts: frozenset[str]) -> Access:
        return cls(hosts, secrets.token_urlsafe(32))

    def allows(self, environ: Mapping[str, object]) -> bool:
        bearer = environ.get("HTTP_AUTHORIZATION")
        expected = f"Bearer {self.token}"
        return (
            isinstance(bearer, str)
            and bearer.isascii()
            and hmac.compare_digest(bearer, expected)
        )


def _response(
    reply: StartResponse,
    status: str,
    content_type: str,
    body: bytes,
    headers: tuple[tuple[str, str], ...] = (),
) -> Iterable[bytes]:
    _ = reply(
        status,
        [
            ("Content-Type", content_type),
            ("Content-Length", str(len(body))),
            *_SECURITY,
            *headers,
        ],
    )
    return (body,)


def _json(
    reply: StartResponse,
    payload: dict[str, object],
    status: str = "200 OK",
    headers: tuple[tuple[str, str], ...] = (),
) -> Iterable[bytes]:
    body = json.dumps(payload, allow_nan=False, separators=(",", ":")).encode()
    return _response(reply, status, "application/json", body, headers)


@dataclass(frozen=True)
class _Error:
    status: str
    code: str
    message: str
    retryable: bool = False
    headers: tuple[tuple[str, str], ...] = ()

    def respond(self, reply: StartResponse) -> Iterable[bytes]:
        return _json(
            reply,
            {
                "api_version": 1,
                "error": {
                    "code": self.code,
                    "message": self.message,
                    "retryable": self.retryable,
                },
            },
            self.status,
            self.headers,
        )


_BAD_HOST = _Error("403 Forbidden", "forbidden", "Host is not allowed")
_BAD_METHOD = _Error(
    "405 Method Not Allowed", "invalid_input", "Use GET", headers=(("Allow", "GET"),)
)
_BAD_QUERY = _Error("400 Bad Request", "invalid_input", "Invalid query parameters")
_NO_TOKEN = _Error(
    "401 Unauthorized",
    "unauthenticated",
    "Dashboard credentials required",
    headers=(("WWW-Authenticate", "Bearer"),),
)
_NO_TARGET = _Error("404 Not Found", "unknown_target", "Dashboard item not found")
_OFFLINE = _Error(
    "503 Service Unavailable",
    "source_unavailable",
    "Dashboard source unavailable",
    True,
)


@final
class DashboardApplication:
    def __init__(
        self,
        read: Read,
        access: Access,
        *,
        assets: Path,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._read = read
        self._access = access
        self._assets = assets
        self._clock = clock

    def __call__(
        self, environ: Mapping[str, object], reply: StartResponse
    ) -> Iterable[bytes]:
        host = environ.get("HTTP_HOST")
        if not isinstance(host, str) or host not in self._access.hosts:
            return _BAD_HOST.respond(reply)
        if environ.get("REQUEST_METHOD") != "GET":
            return _BAD_METHOD.respond(reply)
        path = environ.get("PATH_INFO")
        if not isinstance(path, str):
            return _NO_TARGET.respond(reply)
        if path.startswith("/api/"):
            if not self._access.allows(environ):
                return _NO_TOKEN.respond(reply)
            return self._api(path, environ.get("QUERY_STRING", ""), reply)
        return self._asset(path, reply)

    def _asset(self, path: str, reply: StartResponse) -> Iterable[bytes]:
        asset = _STATIC.get(path)
        if asset is None:
            return _NO_TARGET.respond(reply)
        filename, content_type = asset
        try:
            body = (self._assets / filename).read_bytes()
        except FileNotFoundError:
            return _NO_TARGET.respond(reply)
        except OSError:
            return _OFFLINE.respond(reply)
        return _response(reply, "200 OK", content_type, body)

    def _api(self, path: str, query: object, reply: StartResponse) -> Iterable[bytes]:
        if not path.startswith("/api/v1/"):
            return _NO_TARGET.respond(reply)
        route = route_for(path)
        if route is None:
            return _NO_TARGET.respond(reply)
        try:
            filters = parse_filters(route, query)
        except ValueError:
            return _BAD_QUERY.respond(reply)
        try:
            data = self._read(route.view, route.target, filters, self._clock())
            return _NO_TARGET.respond(reply) if data is None else _json(reply, data)
        except (OSError, ValueError):
            return _OFFLINE.respond(reply)


class Server(Protocol):
    def __call__(self, application: Application, *, host: str, port: int) -> None: ...


def serve(application: Application, server: Server, *, port: int = 8765) -> None:
    """Pass the WSGI application to the runtime adapter on IPv4 loopback."""
    if not 1 <= port <= 65535:
        raise ValueError("invalid dashboard port")
    server(application, host="127.0.0.1", port=port)

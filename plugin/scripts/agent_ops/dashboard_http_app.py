"""Read-only WSGI application for dashboard API v1."""

from __future__ import annotations

import hmac
import json
import re
import secrets
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, final

from agent_ops.dashboard_actions import ActionError
from agent_ops.dashboard_http_actions import ActionGateway
from agent_ops.dashboard_http_details import DetailContext, live_detail
from agent_ops.dashboard_http_routes import Route, parse_filters, route_for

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
    "/dashboard_glance.js": ("dashboard_glance.js", "text/javascript; charset=utf-8"),
    "/dashboard_actions.js": ("dashboard_actions.js", "text/javascript; charset=utf-8"),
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
HOST_HEADER = re.compile(
    r"[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?(?::[0-9]{1,5})?", re.ASCII
)
_TOKEN = re.compile(r"[A-Za-z0-9_-]{32,128}", re.ASCII)


@dataclass(frozen=True, repr=False)
class Access:
    """Exact HTTP Host values and the dashboard's in-memory bearer."""

    hosts: frozenset[str]
    token: str

    def __post_init__(self) -> None:
        if not self.hosts or not all(
            HOST_HEADER.fullmatch(host) for host in self.hosts
        ):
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
    payload: Mapping[str, object],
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
_ACTION_METHOD = _Error(
    "405 Method Not Allowed",
    "invalid_input",
    "Use the action method",
    headers=(("Allow", "GET, POST"),),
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
_ACTION_STATUS = {
    400: "400 Bad Request",
    403: "403 Forbidden",
    404: "404 Not Found",
    409: "409 Conflict",
    503: "503 Service Unavailable",
}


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
        self._actions: ActionGateway | None = None

    def set_actions(self, actions: ActionGateway) -> None:
        self._actions = actions

    def __call__(
        self, environ: Mapping[str, object], reply: StartResponse
    ) -> Iterable[bytes]:
        host = environ.get("HTTP_HOST")
        if not isinstance(host, str) or host not in self._access.hosts:
            return _BAD_HOST.respond(reply)
        path = environ.get("PATH_INFO")
        if not isinstance(path, str):
            return _NO_TARGET.respond(reply)
        if path.startswith("/api/"):
            if not self._access.allows(environ):
                return _NO_TOKEN.respond(reply)
            return self._api(path, environ, reply)
        if environ.get("REQUEST_METHOD") != "GET":
            return _BAD_METHOD.respond(reply)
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

    def _api(
        self, path: str, environ: Mapping[str, object], reply: StartResponse
    ) -> Iterable[bytes]:
        if not path.startswith("/api/v1/"):
            return _NO_TARGET.respond(reply)
        if ActionGateway.matches(path):
            return self._action_route(path, environ, reply)
        if environ.get("REQUEST_METHOD") != "GET":
            return _BAD_METHOD.respond(reply)
        return self._read_route(path, environ, reply)

    def _action_route(
        self, path: str, environ: Mapping[str, object], reply: StartResponse
    ) -> Iterable[bytes]:
        if self._actions is None:
            return _ACTION_METHOD.respond(reply)
        if path == "/api/v1/actions" and environ.get("REQUEST_METHOD") == "POST":
            return self._action(environ, reply)
        if (
            path.startswith("/api/v1/actions/")
            and environ.get("REQUEST_METHOD") == "GET"
        ):
            return self._receipt(path.removeprefix("/api/v1/actions/"), reply)
        return _ACTION_METHOD.respond(reply)

    def _read_route(
        self, path: str, environ: Mapping[str, object], reply: StartResponse
    ) -> Iterable[bytes]:
        route = route_for(path)
        if route is None:
            return _NO_TARGET.respond(reply)
        try:
            filters = parse_filters(route, environ.get("QUERY_STRING", ""))
        except ValueError:
            return _BAD_QUERY.respond(reply)
        try:
            data = self._read_data(route, filters)
        except ActionError as exc:
            return _action_error(exc, reply)
        except (OSError, ValueError):
            return _OFFLINE.respond(reply)
        return _NO_TARGET.respond(reply) if data is None else _json(reply, data)

    def _read_data(
        self, route: Route, filters: Mapping[str, str]
    ) -> dict[str, object] | None:
        now = self._clock()
        data = self._read(route.view, route.target, filters, now)
        context = DetailContext(self._read, self._actions, filters, now)
        return live_detail(context, data, route)

    def _action(
        self, environ: Mapping[str, object], reply: StartResponse
    ) -> Iterable[bytes]:
        if self._actions is None:
            return _NO_TARGET.respond(reply)
        try:
            return _json(reply, self._actions.post(environ, self._clock()))
        except ActionError as exc:
            return _action_error(exc, reply)

    def _receipt(self, request_id: str, reply: StartResponse) -> Iterable[bytes]:
        if self._actions is None:
            return _NO_TARGET.respond(reply)
        try:
            return _json(reply, self._actions.status(request_id))
        except ActionError as exc:
            return _action_error(exc, reply)


def _action_error(exc: ActionError, reply: StartResponse) -> Iterable[bytes]:
    return _Error(
        _ACTION_STATUS[exc.status], exc.code, str(exc), exc.retryable
    ).respond(reply)

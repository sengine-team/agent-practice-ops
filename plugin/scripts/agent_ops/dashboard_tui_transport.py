from __future__ import annotations

import http.client
import json
import urllib.parse
from typing import TYPE_CHECKING

from agent_ops.dashboard_tui_state import JsonMap

if TYPE_CHECKING:
    from collections.abc import Mapping

_MAX_RESPONSE_BYTES = 1_000_000
_LOOPBACK_HOSTS = {"127.0.0.1", "::1"}


class DashboardError(Exception):
    pass


class CredentialsRejected(DashboardError):
    """The server rejected the bearer."""


class DashboardClient:
    def __init__(self, base_url: str, token: str, *, timeout: float = 2.0) -> None:
        address = urllib.parse.urlsplit(base_url.rstrip("/"))
        if (
            address.scheme not in {"http", "https"}
            or address.hostname is None
            or address.query
            or address.fragment
            or not token
            or timeout <= 0
        ):
            raise ValueError(
                "provide an HTTP dashboard URL, token, and positive timeout"
            )
        if address.scheme == "http" and address.hostname not in _LOOPBACK_HOSTS:
            raise ValueError(
                "plain HTTP is permitted only for an explicit loopback host"
            )
        self._host: str = address.hostname
        self._port: int | None = address.port
        self._secure: bool = address.scheme == "https"
        self._prefix: str = address.path.rstrip("/") or "/api/v1"
        self._token: str = token
        self._timeout: float = timeout

    def get(self, path: str, filters: Mapping[str, str] | None = None) -> JsonMap:
        if not path.startswith("/"):
            raise ValueError("dashboard paths start with a slash")
        query = urllib.parse.urlencode(filters or {})
        target = f"{self._prefix}{path}" + (f"?{query}" if query else "")
        connection = (
            http.client.HTTPSConnection if self._secure else http.client.HTTPConnection
        )(self._host, self._port, timeout=self._timeout)
        try:
            connection.request(
                "GET", target, headers={"Authorization": f"Bearer {self._token}"}
            )
            response = connection.getresponse()
            if response.status == 401:
                raise CredentialsRejected("Dashboard credentials were rejected")
            if response.status != 200:
                raise DashboardError(f"dashboard returned HTTP {response.status}")
            payload = response.read(_MAX_RESPONSE_BYTES + 1)
        except (OSError, http.client.HTTPException) as exc:
            raise DashboardError("dashboard is offline") from exc
        finally:
            connection.close()
        if len(payload) > _MAX_RESPONSE_BYTES:
            raise DashboardError("dashboard response is too large")
        try:
            decoded: object = json.loads(payload, object_pairs_hook=JsonMap)
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise DashboardError("dashboard returned invalid JSON") from exc
        if not isinstance(decoded, JsonMap) or decoded.get("api_version") != 1:
            raise DashboardError("dashboard returned an invalid v1 envelope")
        return decoded

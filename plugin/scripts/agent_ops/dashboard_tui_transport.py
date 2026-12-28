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


class ActionRejected(DashboardError):
    """The server rejected an action before it committed."""


class RevisionConflict(ActionRejected):
    """The target changed after the owner reviewed the action."""


class DashboardClient:
    def __init__(self, base_url: str, token: str, *, timeout: float = 2.0) -> None:
        address = urllib.parse.urlsplit(base_url.rstrip("/"))
        extra = address.query or address.fragment or address.username is not None
        if (
            address.scheme not in {"http", "https"}
            or address.hostname is None
            or extra
            or (not token and address.scheme != "https")
            or timeout <= 0
        ):
            raise ValueError(
                "provide an HTTP dashboard URL, token, and positive timeout"
            )
        if address.scheme == "http" and address.hostname not in _LOOPBACK_HOSTS:
            raise ValueError(
                "plain HTTP is permitted only for an explicit loopback host"
            )
        self._origin: str = f"{address.scheme}://{address.netloc}"
        self._host: str = address.hostname
        self._port: int | None = address.port
        self._secure: bool = address.scheme == "https"
        self._prefix: str = address.path.rstrip("/") or "/api/v1"
        self._token: str = token
        self._timeout: float = timeout

    def get(self, path: str, filters: Mapping[str, str] | None = None) -> JsonMap:
        query = urllib.parse.urlencode(filters or {})
        target = f"{path}?{query}" if query else path
        return self._required(self._request(target))

    def post(self, path: str, payload: JsonMap) -> JsonMap:
        result = self._request(path, body=json.dumps(payload).encode())
        return self._required(result)

    @staticmethod
    def _required(result: JsonMap | None) -> JsonMap:
        if result is None:
            raise DashboardError("dashboard returned HTTP 404")
        return result

    def lookup_action(self, request_id: str) -> JsonMap | None:
        return self._request(f"/actions/{request_id}", missing=True)

    def _request(
        self, path: str, *, body: bytes | None = None, missing: bool = False
    ) -> JsonMap | None:
        if not path.startswith("/"):
            raise ValueError("dashboard paths start with a slash")
        status, payload = self._exchange(path, body)
        if status == 404 and missing:
            return None
        if status == 401:
            raise CredentialsRejected("Dashboard credentials were rejected")
        if (
            status == 403
            and not self._token
            and (body is None or b'"identity_rejected"' in payload)
        ):
            raise CredentialsRejected("Dashboard operator identity or origin rejected")
        if status != 200:
            self._raise_for_status(status, payload, action=body is not None)
        if len(payload) > _MAX_RESPONSE_BYTES:
            raise DashboardError("dashboard response is too large")
        try:
            decoded: object = json.loads(payload, object_pairs_hook=JsonMap)
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise DashboardError("dashboard returned invalid JSON") from exc
        if not isinstance(decoded, JsonMap) or (
            body is None and decoded.get("api_version") != 1
        ):
            raise DashboardError("dashboard returned an invalid v1 envelope")
        return decoded

    def _exchange(self, path: str, body: bytes | None) -> tuple[int, bytes]:
        connection = (
            http.client.HTTPSConnection if self._secure else http.client.HTTPConnection
        )(self._host, self._port, timeout=self._timeout)
        headers = {"X-Agent-Ops-Dashboard": "1"}
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        if self._secure:
            headers["Origin"] = self._origin
        method = "GET" if body is None else "POST"
        if body is not None:
            headers["Content-Type"] = "application/json"
        try:
            connection.request(
                method, f"{self._prefix}{path}", body=body, headers=headers
            )
            response = connection.getresponse()
            return response.status, response.read(_MAX_RESPONSE_BYTES + 1)
        except (OSError, http.client.HTTPException) as exc:
            raise DashboardError("dashboard is offline") from exc
        finally:
            connection.close()

    @staticmethod
    def _raise_for_status(status: int, body: bytes, *, action: bool) -> None:
        if not action:
            raise DashboardError(f"dashboard returned HTTP {status}")
        try:
            decoded: object = json.loads(body, object_pairs_hook=JsonMap)
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise DashboardError(f"dashboard returned HTTP {status}") from None
        error = decoded.get("error") if isinstance(decoded, JsonMap) else None
        fields = error if isinstance(error, JsonMap) else JsonMap()
        message, retryable = fields.get("message"), fields.get("retryable")
        if isinstance(message, str) and retryable is False:
            rejected = {"stale_revision": RevisionConflict}.get(
                str(fields.get("code")), ActionRejected
            )
            raise rejected(message)
        raise DashboardError(f"dashboard returned HTTP {status}")

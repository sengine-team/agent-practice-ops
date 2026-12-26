"""Dashboard HTTP transport for owner action requests."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol, cast

from agent_ops.dashboard_actions import ActionError, ActionStatus, Receipt

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping


class _BodyReader(Protocol):
    def read(self, size: int, /) -> object: ...


@dataclass(frozen=True)
class ActionGateway:
    apply: Callable[[object, float], Receipt]
    lookup: Callable[[object], ActionStatus]
    detail: Callable[[str, str], dict[str, object] | None]
    origin: str
    require_origin: bool = False
    allowed_origins: frozenset[str] = frozenset()

    @staticmethod
    def matches(path: str) -> bool:
        return path == "/api/v1/actions" or path.startswith("/api/v1/actions/")

    def post(self, environ: Mapping[str, object], now: float) -> dict[str, str]:
        if not self._same_origin(environ):
            raise ActionError("forbidden")
        return receipt_fields(self.apply(_body(environ), now))

    def status(self, request_id: str) -> dict[str, object]:
        result = self.lookup(request_id)
        return {
            "api_version": 1,
            "receipt": receipt_fields(result.receipt),
            "routing_status": result.routing_status,
        }

    def _same_origin(self, environ: Mapping[str, object]) -> bool:
        origin, host = environ.get("HTTP_ORIGIN"), environ.get("HTTP_HOST")
        allowed = self.allowed_origins or (
            frozenset((self.origin,)) if self.origin else frozenset()
        )
        if self.require_origin:
            return isinstance(host, str) and _is_configured_origin(
                origin, host, allowed
            )
        if origin is None:
            return True
        if not isinstance(host, str):
            return False
        return _is_configured_origin(origin, host, allowed) or _is_loopback_origin(
            origin, host
        )


def _body(environ: Mapping[str, object]) -> object:
    length, stream, content_type = (
        environ.get("CONTENT_LENGTH"),
        environ.get("wsgi.input"),
        environ.get("CONTENT_TYPE"),
    )
    if not isinstance(length, str) or not _valid_length(length):
        raise ActionError("invalid_input")
    if not _json_content_type(content_type):
        raise ActionError("invalid_input")
    if not hasattr(stream, "read"):
        raise ActionError("invalid_input")
    if int(length) > 8192:
        raise ActionError("invalid_input")
    data = cast("_BodyReader", stream).read(int(length))
    if not isinstance(data, bytes) or len(data) != int(length):
        raise ActionError("invalid_input")
    try:
        return json.loads(data.decode("utf-8"), object_pairs_hook=_object)
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
        raise ActionError("invalid_input") from exc


def _object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON member")
        result[key] = value
    return result


def _is_configured_origin(
    origin: object, host: str, configured: frozenset[str]
) -> bool:
    return (
        isinstance(origin, str) and origin in configured and origin == f"https://{host}"
    )


def _is_loopback_origin(origin: object, host: str) -> bool:
    return host.startswith(("127.0.0.1:", "localhost:")) and origin == f"http://{host}"


def _valid_length(length: object) -> bool:
    if not isinstance(length, str) or not length.isascii():
        return False
    return length.isdecimal() and len(length) <= 4


def _json_content_type(content_type: object) -> bool:
    return isinstance(content_type, str) and (
        content_type.split(";", 1)[0].strip().lower() == "application/json"
    )


def receipt_fields(receipt: Receipt) -> dict[str, str]:
    return {
        "request_id": receipt.request_id,
        "kind": receipt.kind,
        "target_id": receipt.target_id,
        "committed_at": receipt.committed_at,
        "result_id": receipt.result_id,
        "state": receipt.state,
    }

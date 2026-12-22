"""Read-only HTTP for maintenance sources."""

from __future__ import annotations

import urllib.error
import urllib.request
from collections.abc import Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol, TypeGuard

if TYPE_CHECKING:
    from collections.abc import Mapping


class SourceError(Exception):
    """A GitHub, registry, or OSV read did not finish."""


@dataclass(frozen=True)
class HttpResponse:
    status: int
    headers: Mapping[str, str]
    body: bytes


class HttpClient(Protocol):
    """One bounded HTTP request. Implementations must not follow a write API."""

    def request(
        self,
        method: str,
        url: str,
        *,
        headers: Mapping[str, str],
        body: bytes | None = None,
    ) -> HttpResponse:
        """Perform ``method`` and return the status, headers, and body."""
        raise NotImplementedError


def _opener() -> urllib.request.OpenerDirector:
    """Open HTTPS without a redirect handler, so Authorization stays on the first host."""
    director = urllib.request.OpenerDirector()
    for handler in (
        urllib.request.ProxyHandler(),
        urllib.request.HTTPHandler(),
        urllib.request.HTTPSHandler(),
        urllib.request.HTTPDefaultErrorHandler(),
        urllib.request.HTTPErrorProcessor(),
    ):
        director.add_handler(handler)
    return director


_OPENER = _opener()


class UrllibClient:
    """Stdlib client with a fixed timeout. Callers decide which statuses fail."""

    def request(
        self,
        method: str,
        url: str,
        *,
        headers: Mapping[str, str],
        body: bytes | None = None,
    ) -> HttpResponse:
        """Send one request. Network failures become ``SourceError``."""
        req = urllib.request.Request(
            url, data=body, headers=dict(headers), method=method
        )
        try:
            with _OPENER.open(req, timeout=30) as response:
                payload = response.read()
                status = getattr(response, "status", 0)
                return HttpResponse(int(status), _headers(response.headers), payload)
        except urllib.error.HTTPError as exc:
            payload = exc.read()
            return HttpResponse(exc.code, _headers(exc.headers), payload)
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise SourceError(f"{method} failed") from exc


def _headers(raw: object) -> dict[str, str]:
    items = getattr(raw, "items", None)
    if not callable(items):
        return {}
    pairs = items()
    if not _is_pairs(pairs):
        return {}
    result: dict[str, str] = {}
    for key, value in pairs:
        if isinstance(key, str) and isinstance(value, str):
            result[key.lower()] = value
    return result


def _is_pairs(value: object) -> TypeGuard[Iterable[tuple[object, object]]]:
    return not isinstance(value, (str, bytes)) and isinstance(value, Iterable)

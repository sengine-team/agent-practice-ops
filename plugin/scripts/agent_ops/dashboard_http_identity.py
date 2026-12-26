"""Identity and request-origin policy for the private Serve listener."""

from __future__ import annotations

import hmac
import json
import tomllib
from dataclasses import dataclass
from email.errors import HeaderParseError
from email.header import decode_header
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping
    from pathlib import Path


def _unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate capability")
    return result


def _capable(value: object, name: str) -> bool:
    if not isinstance(value, str):
        return False
    try:
        parsed: object = json.loads(
            value, object_pairs_hook=_unique, parse_constant=_invalid_constant
        )
    except (ValueError, RecursionError):
        return False
    return (
        isinstance(parsed, dict) and name in parsed and isinstance(parsed[name], list)
    )


def _invalid_constant(_: str) -> None:
    raise ValueError("invalid capability")


def _login(header: str) -> bytes:
    if not header.isascii() or "," in header or not header.isprintable():
        return b""
    try:
        parts = decode_header(header)
        value = "".join(
            part if isinstance(part, str) else part.decode("utf-8")
            for part, encoding in parts
            if encoding in (None, "utf-8")
        )
    except (HeaderParseError, ValueError):
        return b""
    return (
        value.encode()
        if "," not in value
        and value.isprintable()
        and all(enc in (None, "utf-8") for _, enc in parts)
        else b""
    )


def dashboard_settings(path: Path) -> dict[str, object]:
    """Read the ``[dashboard]`` table of the user's ``config.toml``."""
    try:
        with path.open("rb") as stream:
            table: object = tomllib.load(stream).get("dashboard")
    except (OSError, ValueError):
        raise ValueError("Cannot read dashboard identity configuration") from None
    return cast("dict[str,object]", table) if isinstance(table, dict) else {}


def configured_origin(path: Path) -> str:
    """The reverse proxy origin set as ``[dashboard] origin``, or an empty string."""
    origin = dashboard_settings(path).get("origin", "") if path.is_file() else ""
    if not isinstance(origin, str):
        raise ValueError("Set dashboard.origin to an exact HTTPS origin")
    return origin


@dataclass(frozen=True, repr=False)
class ServeIdentity:
    origin: str
    operator: str
    capability: str = ""
    extra_hosts: frozenset[str] = frozenset()

    @property
    def hosts(self) -> frozenset[str]:
        return frozenset((self.origin.removeprefix("https://"), *self.extra_hosts))

    @property
    def origins(self) -> frozenset[str]:
        return frozenset(f"https://{host}" for host in self.hosts)

    @classmethod
    def load(
        cls, path: Path, origin: str, *, extra_hosts: Iterable[str] = ()
    ) -> ServeIdentity:
        settings = dashboard_settings(path)
        login = settings.get("serve_operator_login")
        cap = settings.get("serve_app_cap", "")
        if (
            not isinstance(login, str)
            or not login.strip()
            or "," in login
            or not isinstance(cap, str)
        ):
            raise ValueError(
                "Set dashboard.serve_operator_login and check dashboard.serve_app_cap"
            )
        return cls(origin, login, cap, frozenset(extra_hosts))

    def _api_allows(self, environ: Mapping[str, object]) -> bool:
        site = environ.get("HTTP_SEC_FETCH_SITE")
        origin = environ.get("HTTP_ORIGIN")
        host = environ.get("HTTP_HOST")
        same_origin = (
            isinstance(host, str)
            and origin == f"https://{host}"
            and origin in self.origins
        )
        same_site_get = (
            origin is None
            and site == "same-origin"
            and environ.get("REQUEST_METHOD") == "GET"
        )
        return (
            environ.get("HTTP_X_AGENT_OPS_DASHBOARD") == "1"
            and site in (None, "same-origin")
            and (same_origin or same_site_get)
        )

    def allows(self, environ: Mapping[str, object]) -> bool:
        login = environ.get("HTTP_TAILSCALE_USER_LOGIN")
        if not isinstance(login, str) or not hmac.compare_digest(
            _login(login), self.operator.encode()
        ):
            return False
        if self.capability and not _capable(
            environ.get("HTTP_TAILSCALE_APP_CAPABILITIES"), self.capability
        ):
            return False
        if not str(environ.get("PATH_INFO")).startswith("/api/"):
            return True
        return self._api_allows(environ)

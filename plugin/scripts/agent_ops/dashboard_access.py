"""Dashboard access."""

from __future__ import annotations

import hmac
import re
import secrets
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping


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

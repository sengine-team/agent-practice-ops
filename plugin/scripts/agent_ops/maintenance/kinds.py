"""Map a stored finding kind string onto the closed set."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .core import Kind

_KINDS: dict[str, Kind] = {
    "advisory": "advisory",
    "ci-failure": "ci-failure",
    "ci-missing": "ci-missing",
    "coverage-gap": "coverage-gap",
    "dependency-update": "dependency-update",
    "issue": "issue",
    "upstream-branch": "upstream-branch",
    "upstream-release": "upstream-release",
}


def finding_kind(value: str) -> Kind:
    """Return ``value`` when it is a known finding kind."""
    found = _KINDS.get(value)
    if found is None:
        raise ValueError("finding fields")
    return found

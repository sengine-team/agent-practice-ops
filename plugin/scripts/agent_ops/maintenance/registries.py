"""Read-only crates.io, PyPI, and OSV queries."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING
from urllib.parse import quote

from .core import Advisory, RegistryVersion
from .http import SourceError
from .jsonutil import JsonMap, as_list, as_map, read_value, text_field
from .versions import stable_version, version_order

if TYPE_CHECKING:
    from .core import LockedVersion, Package
    from .http import HttpClient

_USER_AGENT = "agent-ops-maintenance"

__all__ = ["Registries", "stable_version", "version_order"]


class Registries:
    """Read package versions and OSV advisories. It never publishes or yanks."""

    def __init__(self, http: HttpClient) -> None:
        self._http: HttpClient = http

    def versions(self, package: Package) -> tuple[RegistryVersion, ...]:
        """Return published versions for one watched package."""
        try:
            if package.ecosystem == "crates.io":
                return _crate_versions(self._get(_crate_url(package.name)))
            return _pypi_versions(self._get(_pypi_url(package.name)), package)
        except ValueError as exc:
            raise SourceError("registry shape") from exc

    def advisories(self, locked: LockedVersion) -> tuple[Advisory, ...]:
        """Return advisories for one locked package version."""
        payload = {
            "package": {
                "ecosystem": locked.package.ecosystem,
                "name": locked.package.name,
            },
            "version": locked.version,
        }
        body = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode(
            "ascii"
        )
        try:
            raw = self._post("https://api.osv.dev/v1/query", body)
            vulns = raw.get("vulns", [])
            rows = as_list(vulns, "vulns") if vulns is not None else []
            return tuple(_advisory(item) for item in rows)
        except ValueError as exc:
            raise SourceError("osv shape") from exc

    def _get(self, url: str) -> JsonMap:
        response = self._http.request("GET", url, headers={"User-Agent": _USER_AGENT})
        if response.status != 200:
            raise SourceError(f"registry status {response.status}")
        try:
            return as_map(read_value(response.body.decode("utf-8")), "registry")
        except ValueError as exc:
            raise SourceError("registry JSON") from exc

    def _post(self, url: str, body: bytes) -> JsonMap:
        response = self._http.request(
            "POST",
            url,
            headers={"User-Agent": _USER_AGENT, "Content-Type": "application/json"},
            body=body,
        )
        if response.status != 200:
            raise SourceError(f"osv status {response.status}")
        try:
            return as_map(read_value(response.body.decode("utf-8")), "osv")
        except ValueError as exc:
            raise SourceError("osv JSON") from exc


def _crate_url(name: str) -> str:
    return f"https://crates.io/api/v1/crates/{quote(name, safe='')}"


def _pypi_url(name: str) -> str:
    return f"https://pypi.org/pypi/{quote(name, safe='')}/json"


def _crate_versions(payload: JsonMap) -> tuple[RegistryVersion, ...]:
    rows = as_list(payload.get("versions"), "versions")
    found: list[RegistryVersion] = []
    for item in rows:
        row = as_map(item, "version")
        number = text_field(row, "num")
        found.append(
            RegistryVersion(
                number,
                stable=stable_version("crates.io", number),
                yanked=row.get("yanked") is True,
            )
        )
    return tuple(found)


def _pypi_versions(payload: JsonMap, package: Package) -> tuple[RegistryVersion, ...]:
    releases = as_map(payload.get("releases"), "releases")
    found: list[RegistryVersion] = []
    for version, files in releases.items():
        rows = as_list(files, version)
        if not rows:
            continue
        yanked = all(
            isinstance(item, JsonMap) and item.get("yanked") is True for item in rows
        )
        found.append(
            RegistryVersion(
                version,
                stable=stable_version(package.ecosystem, version),
                yanked=yanked,
            )
        )
    return tuple(found)


def _advisory(value: object) -> Advisory:
    row = as_map(value, "vuln")
    modified = row.get("modified")
    if not isinstance(modified, str):
        raise SourceError("advisory modified")
    return Advisory(
        text_field(row, "id"), modified, withdrawn=isinstance(row.get("withdrawn"), str)
    )

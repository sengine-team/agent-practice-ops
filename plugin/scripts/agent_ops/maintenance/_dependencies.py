"""Classify registry updates, OSV advisories and unsupported lock sources."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from ._finding import Finding, digest

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping, Sequence

    from ._config import Ecosystem, Package
    from ._finding import Snapshot

type VersionOrder = Callable[[Ecosystem, str, str], int]


@dataclass(frozen=True)
class RegistryVersion:
    version: str
    stable: bool = True
    yanked: bool = False


def _package_subject(package: Package) -> str:
    return f"{package.ecosystem}:{package.name}"


def dependency_update(
    package: Package,
    installed: Sequence[str],
    available: Sequence[RegistryVersion],
    compare: VersionOrder,
) -> Finding | None:
    """Report the newest stable non-yanked version above a locked version.

    The caller supplies ecosystem ordering. A version still locked for one marker
    or transitive path can be a candidate even if another path is up to date.
    """
    eligible = sorted(
        {row.version for row in available if row.stable and not row.yanked}
    )
    best: str | None = None
    for version in eligible:
        if best is None or compare(package.ecosystem, version, best) > 0:
            best = version
    if best is not None and any(
        compare(package.ecosystem, best, version) > 0 for version in installed
    ):
        return Finding(
            "dependency-update", _package_subject(package), best, actionable=False
        )
    return None


@dataclass(frozen=True, order=True)
class LockedVersion:
    package: Package
    version: str


@dataclass(frozen=True)
class Advisory:
    id: str
    modified: str
    withdrawn: bool = False


def advisory_findings(
    locked: Iterable[LockedVersion],
    results: Mapping[LockedVersion, Sequence[Advisory]] | None,
) -> Snapshot[Finding]:
    """Report active advisories only after every distinct lock coordinate has a result."""
    expected = set(locked)
    if results is None or not expected.issubset(results):
        return None
    affected: dict[tuple[Package, str], set[tuple[str, str]]] = {}
    for coordinate in expected:
        for advisory in results[coordinate]:
            if not advisory.withdrawn:
                key = (coordinate.package, advisory.id)
                affected.setdefault(key, set()).add(
                    (coordinate.version, advisory.modified)
                )
    return tuple(
        Finding(
            "advisory",
            f"{_package_subject(package)}:{advisory}",
            digest(sorted(versions)),
            actionable=True,
        )
        for (package, advisory), versions in sorted(affected.items())
    )


def coverage_gaps(unsupported: Iterable[str]) -> tuple[Finding, ...]:
    """Report unsupported lock sources using adapter-supplied stable descriptors."""
    return tuple(
        Finding("coverage-gap", source, digest(source), actionable=False)
        for source in sorted(set(unsupported))
    )

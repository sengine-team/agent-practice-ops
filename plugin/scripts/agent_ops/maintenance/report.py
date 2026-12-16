"""Evidence references for findings that are not GitHub issues."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .core import Finding, MaintenanceConfig


def evidence(config: MaintenanceConfig, finding: Finding) -> str:
    """Return the evidence reference for one non-issue finding."""
    kind = finding.kind
    subject = finding.subject
    revision = finding.revision
    result = subject
    if kind == "upstream-branch":
        result = f"github:{subject.rsplit(':', 1)[0]}@{revision}"
    elif kind == "upstream-release":
        result = f"github:{subject}"
    elif kind == "dependency-update":
        result = f"registry:{subject}@{revision}"
    elif kind == "advisory":
        result = f"osv:{subject.rsplit(':', 1)[-1]}"
    elif kind == "coverage-gap":
        result = subject
    elif kind in {"ci-failure", "ci-missing"}:
        result = f"github:{config.repo}/actions/{subject}"
    return result

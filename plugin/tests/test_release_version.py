"""``agent-ops --version`` reports the commit its install directory proves."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from agent_ops import release_bundle

if TYPE_CHECKING:
    from pathlib import Path

_COMMIT = "0123456789abcdef0123456789abcdef01234567"
_HOST = "share/agent-practices/host-providers/agent-practice-ops"


@pytest.mark.parametrize(
    ("layout", "commit"),
    [
        (f"{_HOST}/{_COMMIT}", _COMMIT),
        (f"{_HOST}/agy/{_COMMIT}", None),
        (f"elsewhere/{_COMMIT}", None),
        (f"{_HOST}/main", None),
    ],
)
def test_version_reads_the_commit_of_a_versioned_install(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, layout: str, commit: str | None
) -> None:
    module = tmp_path / layout / "plugin/scripts/agent_ops/release_bundle.py"
    module.parent.mkdir(parents=True)
    module.touch()
    monkeypatch.setattr(release_bundle, "__file__", str(module))
    assert release_bundle.version() == {"commit": commit, "digest": None}

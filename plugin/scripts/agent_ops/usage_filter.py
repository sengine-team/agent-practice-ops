"""Select token accounting records from large local transcripts."""

from __future__ import annotations

import subprocess
from pathlib import Path

# Small transcripts and Claude replays cost as much or more CPU in the helper.
_MIN_BYTES = 2 * 1024 * 1024


def filtered_text(path: Path, host: str) -> str | None:
    """Use the original parser on missing binaries, archives or unusual documents."""
    if host != "codex":
        return None
    try:
        if path.stat().st_size < _MIN_BYTES or not path.is_file():
            return None
        helper = Path.home() / ".local/libexec/agent-ops/ops-usage-filter-v1"
        if not helper.is_file():
            return None
        with path.open("rb") as source:
            result = subprocess.run(
                [str(helper), host],
                stdin=source,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=2,
                check=True,
            )
        return result.stdout.decode("utf-8")
    except (OSError, UnicodeError, subprocess.SubprocessError):
        return None

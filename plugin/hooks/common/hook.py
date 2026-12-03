#!/usr/bin/env python3
"""agent-runs hook entry point for Claude, Codex and Grok.

The host is named by ``AGENT_RUNS_HOOK_HOST`` and the event by the first
argument. This file only puts ``<plugin root>/scripts`` on ``sys.path`` and
calls ``agent_runs.hook.main``. It exits 0 even when the plugin cannot be
imported, so a broken install never blocks the agent.
"""

from __future__ import annotations

import sys
from pathlib import Path


def _run() -> int:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
    try:
        from agent_runs.hook import main
    except Exception as exc:
        # A broken install must not block the agent; say why on stderr.
        _ = sys.stderr.write(f"agent-runs: cannot load the hook: {exc!r}\n")
        return 0
    return main()


if __name__ == "__main__":
    raise SystemExit(_run())

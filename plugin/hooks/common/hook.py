#!/usr/bin/env python3
"""agent-ops hook entry point for Claude, Codex and Grok.

The host is named by ``AGENT_RUNS_HOOK_HOST`` and the event by the first
argument. This file only puts ``<plugin root>/scripts`` on ``sys.path`` and
calls ``agent_ops.hook.main``. It exits 0 even when the plugin cannot be
imported, so a broken install never blocks the agent.
"""

from __future__ import annotations

import sys
from pathlib import Path


def _run() -> int:
    if sys.version_info >= (3, 15):
        # Load each module on first use: most calls need under half of them.
        sys.set_lazy_imports("all")
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
    try:
        from agent_ops.hook import main

        return main()  # inside the try: it may load modules of its own
    except Exception as exc:
        # A broken install must not block the agent; say why on stderr.
        _ = sys.stderr.write(f"agent-ops: cannot load the hook: {exc!r}\n")
        return 0


if __name__ == "__main__":
    raise SystemExit(_run())

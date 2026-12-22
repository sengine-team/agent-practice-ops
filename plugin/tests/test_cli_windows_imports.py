"""The command line must load where the Unix-only standard modules are missing."""

import subprocess
import sys
from pathlib import Path

SCRIPTS = Path(__file__).parents[1] / "scripts"
# Modules and names Windows CPython lacks. CI's Windows shims supply fcntl and pwd.
PROBE = """
import socketserver, sys
for name in ("_curses", "resource", "grp", "termios", "pty"):
    sys.modules[name] = None
for name in [n for n in dir(socketserver) if "Unix" in n or n.startswith("Fork")]:
    delattr(socketserver, name)
import agent_ops.cli
print("loaded")
"""


def test_command_line_loads_without_unix_only_modules() -> None:
    result = subprocess.run(
        [sys.executable, "-c", PROBE],
        cwd=SCRIPTS,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert (result.returncode, result.stdout) == (0, "loaded\n"), result.stderr

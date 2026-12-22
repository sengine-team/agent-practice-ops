"""Read Agent Practice Sprawl configuration through its installed command."""

from __future__ import annotations

import json
import shlex
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, TypeGuard

if TYPE_CHECKING:
    from subprocess import CompletedProcess

SPRAWL_COMMAND = "agent-practice-sprawl"
SPRAWL_TOML = "agent-practice-sprawl.toml"
LOAD_TIMEOUT_SECONDS = 5.0


@dataclass(frozen=True)
class SprawlModule:
    """The source and test patterns of one Sprawl module."""

    name: str
    paths: tuple[str, ...]
    tests: tuple[str, ...] = ()


@dataclass(frozen=True)
class SprawlConfig:
    """The part of a Sprawl configuration Agent Ops needs."""

    tests: tuple[str, ...]
    modules: tuple[SprawlModule, ...]


_LOAD_PROGRAM = """
import json
import sys
from pathlib import Path

from agent_practice_sprawl.config import ConfigError, load_config, parse_config

root = Path(sys.argv[1])
config_path = Path(sys.argv[2])
try:
    if config_path.name == "agent-practice-sprawl.toml":
        config = load_config(root)
    else:
        config = parse_config(config_path.read_text(encoding="utf-8"))
except (ConfigError, OSError) as error:
    print(json.dumps({"error": str(error)}))
    raise SystemExit(2)

print(
    json.dumps(
        {
            "tests": config.tests,
            "modules": [
                {"name": module.name, "paths": module.paths, "tests": module.tests}
                for module in config.modules
            ],
        }
    )
)
"""


def sprawl_command() -> str | None:
    """Return the installed Agent Practice Sprawl command, if it is on PATH."""
    import shutil

    return shutil.which(SPRAWL_COMMAND)


def command_python(command: str) -> Path | None:
    """Return the interpreter named by a Python console-script wrapper."""
    try:
        first_line = Path(command).read_text(encoding="utf-8").splitlines()[0]
    except (IndexError, OSError, UnicodeDecodeError):
        return None
    if not first_line.startswith("#!"):
        return None
    try:
        words = shlex.split(first_line[2:])
    except ValueError:
        return None
    if not words:
        return None
    interpreter = Path(words[0])
    return interpreter if interpreter.is_file() else None


def _object_list(value: object) -> TypeGuard[list[object]]:
    return isinstance(value, list)


def _string_object(value: object) -> TypeGuard[dict[str, object]]:
    # JSON object keys are strings. This narrows the decoder boundary.
    return isinstance(value, dict)


def _strings(value: object) -> tuple[str, ...] | None:
    if not _object_list(value):
        return None
    strings: list[str] = []
    for item in value:
        if not isinstance(item, str):
            return None
        strings.append(item)
    return tuple(strings)


def _module(value: object) -> SprawlModule | None:
    if not _string_object(value):
        return None
    name = value.get("name")
    paths, tests = _strings(value.get("paths")), _strings(value.get("tests"))
    if not isinstance(name, str) or paths is None or tests is None:
        return None
    return SprawlModule(name=name, paths=paths, tests=tests)


def _decode(output: str) -> SprawlConfig | str:
    try:
        raw: object = json.loads(output)
    except json.JSONDecodeError as error:
        return f"agent-practice-sprawl returned invalid JSON: {error}"
    if not _string_object(raw):
        return "agent-practice-sprawl returned a non-object configuration"
    error = raw.get("error")
    tests = _strings(raw.get("tests"))
    rows = raw.get("modules")
    parsed = _modules(rows) if _object_list(rows) else None
    if isinstance(error, str):
        return error
    if tests is None or not _object_list(rows) or parsed is None:
        return "agent-practice-sprawl returned an invalid configuration shape"
    return SprawlConfig(tests=tests, modules=parsed)


def _modules(rows: list[object]) -> tuple[SprawlModule, ...] | None:
    parsed: list[SprawlModule] = []
    for row in rows:
        module = _module(row)
        if module is None:
            return None
        parsed.append(module)
    return tuple(parsed)


def _run_parser(
    interpreter: Path, root: Path, config_path: Path
) -> CompletedProcess[str] | str:
    import subprocess

    try:
        return subprocess.run(
            [str(interpreter), "-I", "-c", _LOAD_PROGRAM, str(root), str(config_path)],
            check=False,
            capture_output=True,
            text=True,
            timeout=LOAD_TIMEOUT_SECONDS,
        )
    except OSError as error:
        return f"cannot run {SPRAWL_COMMAND}: {error}"
    except subprocess.TimeoutExpired:
        return (
            f"{SPRAWL_COMMAND} did not read the config within {LOAD_TIMEOUT_SECONDS:g}s"
        )


def load_config(root: Path, config_path: Path) -> SprawlConfig | str:
    """Read one config through the Python environment owning the CLI command."""
    command = sprawl_command()
    interpreter = command_python(command) if command is not None else None
    if interpreter is None:
        return f"{SPRAWL_COMMAND} is not available through a readable Python wrapper"
    result = _run_parser(interpreter, root, config_path)
    if isinstance(result, str):
        return result
    decoded = _decode(result.stdout)
    if isinstance(decoded, str):
        return decoded
    if result.returncode != 0:
        return result.stderr.strip() or f"{SPRAWL_COMMAND} exited {result.returncode}"
    return decoded


def run_strict_check(root: Path, env: dict[str, str]) -> int:
    """Run the installed check without updating the repository baseline."""
    import subprocess

    return subprocess.run(
        [SPRAWL_COMMAND, "check", "--strict", "--no-update"],
        cwd=root,
        env=env,
        check=False,
    ).returncode

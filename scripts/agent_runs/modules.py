"""Which ``agent-practice-sprawl.toml`` module a path belongs to (plan 2b, rulings R1 and R2).

agent-runs does not copy sprawl's module rules: it imports
``sprawl`` from the sprawl plugin and calls
``sprawl.config.load_config(root)`` and
``sprawl.lines.module_of(cfg, path)``. The scripts folder is found, in
order, through ``AGENT_RUNS_SPRAWL_SCRIPTS``, the sibling plugin in a
checkout (``<plugin root>/../sprawl/scripts``), and the installed
cache layout (``<plugin root>/../../sprawl/<version>/scripts``, newest
version folder first). The package itself sits in that folder's ``lib``.

A repo with no ``agent-practice-sprawl.toml``, nor the old ``growth.toml`` that sprawl
still reads, has one module, ``unassigned``. A repo whose
``agent-practice-sprawl.toml`` cannot be read, or where sprawl cannot be imported, gives
a ``ModuleMap`` that is not ``available``: the hook then lets the write
through and logs ``scope-unavailable``, while the integrator must refuse.
"""

from __future__ import annotations

import importlib
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Literal, TypeGuard

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

ENV_SCRIPTS = "AGENT_RUNS_SPRAWL_SCRIPTS"
SPRAWL_TOML = "agent-practice-sprawl.toml"
CURRENT_TOML = "sprawl.toml"
FORMER_TOML = "growth.toml"
LIB = "lib"
UNASSIGNED = "unassigned"
TESTS_MODULE = "tests"
TEST_DIRS = frozenset({"tests", "test"})
PACKAGE = "sprawl"

type ModulesState = Literal["sprawl-toml", "no-sprawl-toml", "unavailable"]


def _unassigned(_path: str) -> str:
    return UNASSIGNED


@dataclass(frozen=True)
class ModuleMap:
    """How one repo's paths map to its ``agent-practice-sprawl.toml`` modules.

    ``state`` is ``unavailable`` when the repo has a ``agent-practice-sprawl.toml`` that
    could not be used; ``reason`` then says why, and every path maps to
    ``unassigned``. Callers that must not fail open check ``available``.
    """

    state: ModulesState
    reason: str = ""
    test_globs: tuple[str, ...] = ()
    lookup: Callable[[str], str] = field(default=_unassigned)
    # The module names a unit may list: agent-practice-sprawl.toml's, and ``unassigned``.
    names: frozenset[str] = frozenset({UNASSIGNED})

    @property
    def available(self) -> bool:
        return self.state != "unavailable"

    def module_of(self, path: str) -> str:
        """The module of a repo-relative POSIX path."""
        return self.lookup(path)


def _has_package(scripts: Path) -> bool:
    return (scripts / LIB / PACKAGE / "__init__.py").is_file()


def has_config(root: Path) -> bool:
    """True when ``root`` holds a supported current or legacy config."""
    return any(
        (root / name).is_file() for name in (SPRAWL_TOML, CURRENT_TOML, FORMER_TOML)
    )


def _plugin_root() -> Path:
    return Path(__file__).resolve().parents[2]


def sprawl_scripts(environ: Mapping[str, str] | None = None) -> Path | None:
    """The folder that holds the ``sprawl`` package, or None."""
    env = os.environ if environ is None else environ
    named = env.get(ENV_SCRIPTS, "").strip()
    if named and _has_package(Path(named)):
        return Path(named).resolve()
    root = _plugin_root()
    sibling = root.parent / "sprawl" / "scripts"
    if _has_package(sibling):
        return sibling.resolve()
    cached = [
        version / "scripts"
        for version in (root.parent.parent / "sprawl").glob("*")
        if _has_package(version / "scripts")
    ]
    if not cached:
        return None
    newest = max(cached, key=lambda scripts: scripts.parent.stat().st_mtime)
    return newest.resolve()


def _is_tuple(value: object) -> TypeGuard[tuple[object, ...]]:
    return isinstance(value, tuple)


def _strings(value: object) -> tuple[str, ...] | None:
    if not _is_tuple(value):
        return None
    found: list[str] = []
    for item in value:
        if not isinstance(item, str):
            return None
        found.append(item)
    return tuple(found)


def _module_names(value: object) -> tuple[str, ...] | None:
    """The ``name`` of each sprawl ``Module``; None when one has none."""
    if not _is_tuple(value):
        return None
    found: list[str] = []
    for module in value:
        name: object = getattr(module, "name", None)
        if not isinstance(name, str):
            return None
        found.append(name)
    return tuple(found)


def load_modules(root: Path, environ: Mapping[str, str] | None = None) -> ModuleMap:
    """Read ``root/agent-practice-sprawl.toml`` through sprawl; never raises."""
    if not has_config(root):
        return ModuleMap("no-sprawl-toml")
    scripts = sprawl_scripts(environ)
    if scripts is None:
        return ModuleMap(
            "unavailable", reason="sprawl is not installed next to agent-runs"
        )
    lib = str(scripts / LIB)
    if lib not in sys.path:
        sys.path.append(lib)
    try:
        config = importlib.import_module(f"{PACKAGE}.config")
        lines = importlib.import_module(f"{PACKAGE}.lines")
    except Exception as exc:
        # Any import failure means sprawl cannot be used; say why.
        return ModuleMap("unavailable", reason=f"cannot import sprawl: {exc!r}")
    load: object = getattr(config, "load_config", None)
    parse: object = getattr(config, "parse_config", None)
    error: object = getattr(config, "ConfigError", None)
    module_of: object = getattr(lines, "module_of", None)
    if not (
        callable(load)
        and callable(parse)
        and callable(module_of)
        and isinstance(error, type)
        and issubclass(error, Exception)
    ):
        return ModuleMap(
            "unavailable", reason="sprawl lacks load_config, parse_config or module_of"
        )
    try:
        config_path = root / SPRAWL_TOML
        if config_path.is_file():
            cfg: object = parse(config_path.read_text(encoding="utf-8"))
        else:
            cfg = load(root)
    except (OSError, error) as exc:
        return ModuleMap("unavailable", reason=f"agent-practice-sprawl.toml: {exc}")
    globs = _strings(getattr(cfg, "tests", ()))
    if globs is None:
        return ModuleMap(
            "unavailable", reason="agent-practice-sprawl.toml: tests is not a list"
        )
    names = _module_names(getattr(cfg, "modules", ()))
    if names is None:
        return ModuleMap(
            "unavailable", reason="agent-practice-sprawl.toml: modules have no names"
        )

    def lookup(path: str) -> str:
        found = module_of(cfg, path)
        return found if isinstance(found, str) else UNASSIGNED

    return ModuleMap(
        "sprawl-toml",
        test_globs=globs,
        lookup=lookup,
        names=frozenset({UNASSIGNED, *names}),
    )


def _name(text: str) -> str:
    return text.replace("-", "_")


def is_test_for(
    path: str, module: str, *, path_module: str, test_globs: Sequence[str]
) -> bool:
    """Whether ``path`` is a test for ``module``, so its unit may write it.

    It is when sprawl puts the path in no module, or in ``tests``; it
    sits under a ``tests/`` or ``test/`` folder, or matches a ``[growth]
    tests`` glob; and its file stem names the module (``test_proofs.py``,
    ``test_proofs_more.py``, ``proofs_test.py``) or one of its folders does
    (``tests/proofs/test_x.py``). Hyphens and underscores count as the same.
    """
    if path_module not in (UNASSIGNED, TESTS_MODULE):
        return False
    posix = PurePosixPath(path)
    folders = posix.parts[:-1]
    in_tests = any(part in TEST_DIRS for part in folders) or any(
        posix.full_match(glob) for glob in test_globs
    )
    if not in_tests:
        return False
    name = _name(module)
    stem = _name(posix.stem).removeprefix("test_").removesuffix("_test")
    if stem == name or stem.startswith(f"{name}_"):
        return True
    return any(_name(part) == name for part in folders)

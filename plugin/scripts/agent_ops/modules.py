"""Map paths to Agent Practice Sprawl modules.

The installed Agent Practice Sprawl command parses configurations in its own
isolated Python environment. This module keeps path matching and the cache
local, so a hook never starts that command once for every changed path.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Literal

from agent_ops import sprawl_api
from agent_ops.landing_scope import (
    CURRENT_TOML as CURRENT_TOML,
)
from agent_ops.landing_scope import (
    FORMER_TOML as FORMER_TOML,
)
from agent_ops.landing_scope import (
    SPRAWL_TOML as SPRAWL_TOML,
)
from agent_ops.landing_scope import (
    LandingDiff as LandingDiff,
)
from agent_ops.landing_scope import (
    LandingScopeError as LandingScopeError,
)
from agent_ops.landing_scope import (
    added_modules as added_modules,
)
from agent_ops.landing_scope import (
    verify_module_scope as verify_module_scope,
)
from agent_ops.sprawl_api import sprawl_command as sprawl_command

if TYPE_CHECKING:
    from collections.abc import Sequence

    from agent_ops.sprawl_api import SprawlModule as _Module

UNASSIGNED = "unassigned"
TESTS_MODULE = "tests"
TEST_DIRS = frozenset({"tests", "test"})

type ModulesState = Literal["sprawl-toml", "no-sprawl-toml", "unavailable"]
type CacheKey = tuple[Path, str, int, int]

_CACHE: dict[CacheKey, ModuleMap] = {}


@dataclass(frozen=True)
class ModuleMap:
    """The modules and test globs declared by one repository.

    ``unavailable`` keeps hook enforcement fail-open. The unit initializer
    and integrator check ``available`` and refuse instead.
    """

    state: ModulesState
    reason: str = ""
    test_globs: tuple[str, ...] = ()
    rules: tuple[_Module, ...] = ()
    names: frozenset[str] = frozenset({UNASSIGNED})

    @property
    def available(self) -> bool:
        return self.state != "unavailable"

    def module_of(self, path: str) -> str:
        """Return the module containing a repo-relative POSIX path."""
        posix = PurePosixPath(path)
        for module in self.rules:
            if any(posix.full_match(glob) for glob in module.paths):
                return module.name
        return UNASSIGNED

    def owner_of(self, path: str) -> str:
        """Return the module whose source or test globs contain ``path``."""
        posix = PurePosixPath(path)
        for module in self.rules:
            if any(posix.full_match(glob) for glob in (*module.paths, *module.tests)):
                return module.name
        return UNASSIGNED


def _config_path(root: Path) -> Path | None:
    for name in (SPRAWL_TOML, CURRENT_TOML, FORMER_TOML):
        path = root / name
        if path.is_file():
            return path
    return None


def has_config(root: Path) -> bool:
    """Return whether ``root`` has a canonical or supported legacy config."""
    return _config_path(root) is not None


def _cache_key(root: Path, config_path: Path) -> CacheKey | None:
    try:
        stat = config_path.stat()
    except OSError:
        return None
    return (root.resolve(), config_path.name, stat.st_mtime_ns, stat.st_size)


def load_modules(root: Path) -> ModuleMap:
    """Read a supported config through Agent Practice Sprawl without raising."""
    config_path = _config_path(root)
    if config_path is None:
        return ModuleMap("no-sprawl-toml")
    key = _cache_key(root, config_path)
    if key is not None and (cached := _CACHE.get(key)) is not None:
        return cached
    loaded = sprawl_api.load_config(root, config_path)
    if isinstance(loaded, str):
        return ModuleMap("unavailable", reason=f"{config_path.name}: {loaded}")
    result = ModuleMap(
        "sprawl-toml",
        test_globs=loaded.tests,
        rules=loaded.modules,
        names=frozenset({UNASSIGNED, *(module.name for module in loaded.modules)}),
    )
    if key is not None:
        _CACHE[key] = result
    return result


def _name(text: str) -> str:
    return text.replace("-", "_")


def is_test_for(
    path: str, module: str, *, path_module: str, test_globs: Sequence[str]
) -> bool:
    """Whether ``path`` is a test for ``module``, so its unit may write it."""
    if path_module not in (UNASSIGNED, TESTS_MODULE):
        return False
    posix = PurePosixPath(path)
    folders = posix.parts[:-1]
    in_tests = any(part in TEST_DIRS for part in folders) or any(
        posix.full_match(glob) for glob in test_globs
    )
    if not in_tests:
        return False
    name = _name(module.rsplit(".", 1)[-1])
    if not name:
        return False
    stem = _name(posix.stem).removeprefix("test_").removesuffix("_test")
    if stem == name or stem.startswith(f"{name}_"):
        return True
    return any(_name(part) == name for part in folders)

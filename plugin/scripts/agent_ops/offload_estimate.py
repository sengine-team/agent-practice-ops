"""Deterministic pre-flight workload estimate from repo files and mode."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_ops.host_spread import gpu_need

if TYPE_CHECKING:
    from pathlib import Path

_LIGHT_MODES = frozenset({"investigate", "review", "garden"})
_BUILD_MODES = frozenset({"build", "release"})
_HEAVY_CLASSES = frozenset({"ci", "fuzz"})


@dataclass(frozen=True)
class WorkloadEstimate:
    """Zero-LLM estimate used by dispatch placement and summaries."""

    workload_class: str
    needs_build: bool
    needs_gpu: bool
    est_ram_gb: int
    cpu_heavy: bool
    gpu_gib: float = 0.0

    def as_dict(self) -> dict[str, object]:
        """JSON-ready estimate record."""
        return {name: getattr(self, name) for name in self.__dataclass_fields__}

    def summary(self, machine: str) -> str:
        """One-line dispatch summary."""
        build = "true" if self.needs_build else "false"
        gpu = "true" if self.needs_gpu else "false"
        heavy = "true" if self.cpu_heavy else "false"
        return (
            f"estimate workload_class={self.workload_class} needs_build={build} "
            f"needs_gpu={gpu} gpu_gib={self.gpu_gib:g} est_ram_gb={self.est_ram_gb} "
            f"cpu_heavy={heavy} machine={machine}"
        )


def estimate_workload(
    repo: Path,
    mode: str,
    workload: str = "",
    *,
    gpu: float = 0.0,
) -> WorkloadEstimate:
    """Inspect the repo fingerprint and combine it with mode and the GPU GiB need."""
    kind, ram, heavy = _fingerprint(_repo_root(repo))
    light = mode in _LIGHT_MODES or kind == "docs"
    needs_build = (not light) and mode in _BUILD_MODES and kind != "docs"
    needs_gpu = gpu > 0 or workload == "gpu"
    chosen = workload or ("gpu" if needs_gpu else _mode_class(mode))
    if chosen in _HEAVY_CLASSES:
        needs_build = True
        ram = max(ram, 8)
        heavy = True
        light = False
    return WorkloadEstimate(
        chosen,
        needs_build,
        needs_gpu,
        1 if light else ram,
        heavy and (needs_build or chosen in _HEAVY_CLASSES),
        gpu_need(gpu or needs_gpu),
    )


def _mode_class(mode: str) -> str:
    return "build" if mode == "release" else mode


def _repo_root(repo: Path) -> Path:
    if (repo / ".git").exists():
        return repo
    for parent in repo.parents:
        marker = parent / ".git"
        if marker.is_file() or (marker / "HEAD").is_file():
            return parent
    return repo


def _fingerprint(repo: Path) -> tuple[str, int, bool]:
    if (repo / "Cargo.toml").is_file():
        return "rust", 8, True
    if (repo / "CMakeLists.txt").is_file() or (repo / "meson.build").is_file():
        return "cpp", 8, True
    package = repo / "package.json"
    if package.is_file():
        text = package.read_text(encoding="utf-8")
        ram = (
            4
            if "playwright" in text or (repo / "playwright.config.ts").is_file()
            else 3
        )
        return "ts", ram, False
    if (repo / "pyproject.toml").is_file():
        return "python", 2, False
    return "docs", 1, False

"""Deterministic pre-flight workload estimate from repo files and mode."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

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

    def as_dict(self) -> dict[str, object]:
        """JSON-ready estimate record."""
        return {
            "workload_class": self.workload_class,
            "needs_build": self.needs_build,
            "needs_gpu": self.needs_gpu,
            "est_ram_gb": self.est_ram_gb,
            "cpu_heavy": self.cpu_heavy,
        }

    def summary(self, machine: str) -> str:
        """One-line dispatch summary."""
        build = "true" if self.needs_build else "false"
        gpu = "true" if self.needs_gpu else "false"
        heavy = "true" if self.cpu_heavy else "false"
        return (
            f"estimate workload_class={self.workload_class} needs_build={build} "
            f"needs_gpu={gpu} est_ram_gb={self.est_ram_gb} cpu_heavy={heavy} "
            f"machine={machine}"
        )


def estimate_workload(
    repo: Path,
    mode: str,
    workload: str = "",
    *,
    gpu: bool = False,
) -> WorkloadEstimate:
    """Inspect the repo fingerprint and combine it with mode and flags."""
    kind, ram, heavy = _fingerprint(_repo_root(repo))
    light = mode in _LIGHT_MODES or kind == "docs"
    needs_build = (not light) and mode in _BUILD_MODES and kind != "docs"
    needs_gpu = gpu or workload == "gpu"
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
    )


def _mode_class(mode: str) -> str:
    return "build" if mode == "release" else mode


def _repo_root(repo: Path) -> Path:
    if (repo / ".git").exists():
        return repo
    for parent in repo.parents:
        if (parent / ".git").exists():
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

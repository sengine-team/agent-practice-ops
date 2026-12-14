from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import argparse
    from collections.abc import Mapping
    from pathlib import Path

PROFILES: tuple[str, ...] = (
    "oversee",
    "investigate",
    "release",
    "python-build",
    "rust-build",
    "cpp-build",
    "web-build",
    "docs-only",
    "full",
)
_CORE = frozenset({"agent-ops", "agent-knowledge"})
_SUITE = frozenset(
    {
        "agent-practice-builds",
        "agent-practice-docs",
        "agent-practice-sprawl",
        "sprawl",
        "writing-docs",
    }
)
_BUILD = (
    _CORE | _SUITE | frozenset({"adversarial-review", "agent-practice-architecture"})
)
_SHELL = frozenset({"writing-bash", "writing-posix-shell"})
_KEEP: dict[str, frozenset[str]] = {
    "oversee": _CORE,
    "investigate": _BUILD,
    "release": _CORE | _SUITE | frozenset({"release-and-deploy", "git-cleanup"}),
    "python-build": _BUILD | _SHELL | frozenset({"writing-python"}),
    "rust-build": _BUILD | _SHELL | frozenset({"writing-rust"}),
    "cpp-build": _BUILD | _SHELL | frozenset({"writing-cpp", "clangd-lsp"}),
    "web-build": _BUILD
    | frozenset(
        {
            "writing-typescript",
            "writing-js",
            "writing-css",
            "writing-html",
            "modern-web-guidance",
        }
    ),
    "docs-only": _CORE | frozenset({"agent-practice-docs", "writing-docs", "sprawl"}),
}


def add_profile_flag(cmd: argparse.ArgumentParser) -> None:
    _ = cmd.add_argument(
        "--profile",
        choices=PROFILES,
        default="",
        help="capability profile; default derives from --mode and the repo fingerprint",
    )


def select_profile(mode: str, repo: Path, override: str = "") -> str:
    if override:
        if override not in PROFILES:
            raise ValueError(f"invalid profile {override!r}")
        return override
    if mode in {"oversee", "route"}:
        return "oversee"
    if mode in {"investigate", "review"}:
        return "investigate"
    if mode == "garden":
        return "docs-only"
    if mode == "release":
        return "release"
    return {
        "rust": "rust-build",
        "cpp": "cpp-build",
        "ts": "web-build",
        "python": "python-build",
    }.get(_repo_kind(_repo_root(repo)), "docs-only")


def claude_plugin_map(profile: str, catalog: Mapping[str, bool]) -> dict[str, bool]:
    keep = _KEEP.get(profile, frozenset())
    return {
        plugin_id: bool(enabled and plugin_id.split("@", 1)[0] in keep)
        for plugin_id, enabled in catalog.items()
    }


def _repo_root(repo: Path) -> Path:
    if (repo / ".git").exists():
        return repo
    return next((parent for parent in repo.parents if (parent / ".git").exists()), repo)


def _repo_kind(repo: Path) -> str:
    if (repo / "Cargo.toml").is_file():
        return "rust"
    if (repo / "CMakeLists.txt").is_file() or (repo / "meson.build").is_file():
        return "cpp"
    if (repo / "package.json").is_file():
        return "ts"
    return "python" if (repo / "pyproject.toml").is_file() else "docs"

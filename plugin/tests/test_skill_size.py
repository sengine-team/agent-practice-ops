"""Keep every shipped skill small enough for `agy plugin validate --strict`."""

from __future__ import annotations

from pathlib import Path

import pytest

_SKILLS = Path(__file__).resolve().parents[1] / "skills"
_AGY_STRICT_LIMIT = 24_000
_SKILL_FILES = sorted(_SKILLS.glob("*/SKILL.md"))


def test_skill_files_are_found() -> None:
    assert _SKILL_FILES, f"no SKILL.md files under {_SKILLS}"


@pytest.mark.parametrize("skill", _SKILL_FILES, ids=lambda path: path.parent.name)
def test_skill_fits_agy_strict_limit(skill: Path) -> None:
    size = skill.stat().st_size
    assert size <= _AGY_STRICT_LIMIT, (
        f"{skill.relative_to(_SKILLS.parent)} is {size:,} bytes; agy plugin validate --strict "
        f"rejects skills over {_AGY_STRICT_LIMIT:,} bytes. Move reference detail into "
        "references/ and link it."
    )


def test_skill_links_resolve() -> None:
    missing = [
        f"{skill.relative_to(_SKILLS.parent)} -> {target}"
        for skill in _SKILL_FILES
        for target in _relative_links(skill.read_text(encoding="utf-8"))
        if not (skill.parent / target).exists()
    ]
    assert not missing, f"broken skill links: {missing}"


def _relative_links(text: str) -> list[str]:
    links: list[str] = []
    for part in text.split("](")[1:]:
        target = part.split(")", 1)[0].split("#", 1)[0]
        if target and "://" not in target and not target.startswith(("<", "/")):
            links.append(target)
    return links

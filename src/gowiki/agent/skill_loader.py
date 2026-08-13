"""Skill loader — reads procedural skill specs from skills/ directory.

Each skill is a directory under skills/{name}/ containing:
  - SKILL.md        — main procedural spec (required)
  - references/     — optional sub-specs loaded on demand

The loader exposes:
  - load(name)      — returns the full skill spec as a string
  - list_skills()   — returns available skill names
  - load_reference(name, ref) — returns a reference sub-spec
"""

from __future__ import annotations

from pathlib import Path

# Default skills root relative to project root
_DEFAULT_SKILLS_ROOT = Path(__file__).resolve().parent.parent.parent.parent / "skills"


def _find_skills_root() -> Path:
    """Find the skills/ root, searching up from cwd."""
    cwd = Path.cwd()
    for parent in [cwd, *cwd.parents]:
        candidate = parent / "skills"
        if candidate.is_dir():
            return candidate
    return _DEFAULT_SKILLS_ROOT


def load(name: str, skills_root: Path | None = None) -> str:
    """Load a skill's SKILL.md content. Raises FileNotFoundError if missing."""
    root = skills_root or _find_skills_root()
    skill_path = root / name / "SKILL.md"
    if not skill_path.exists():
        raise FileNotFoundError(f"Skill '{name}' not found at {skill_path}")
    return skill_path.read_text(encoding="utf-8")


def load_reference(name: str, ref: str, skills_root: Path | None = None) -> str:
    """Load a reference sub-spec from skills/{name}/references/{ref}."""
    root = skills_root or _find_skills_root()
    ref_path = root / name / "references" / ref
    if not ref_path.exists():
        raise FileNotFoundError(f"Skill reference '{name}/{ref}' not found at {ref_path}")
    return ref_path.read_text(encoding="utf-8")


def list_skills(skills_root: Path | None = None) -> list[str]:
    """Return sorted list of available skill names."""
    root = skills_root or _find_skills_root()
    if not root.exists():
        return []
    return sorted(
        d.name for d in root.iterdir()
        if d.is_dir() and (d / "SKILL.md").exists()
    )

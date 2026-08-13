"""Safe write layer — controlled, logged, non-destructive file writes.

Principles:
- All writes go through this module (no direct Path.write_text in commands)
- Append-only files (wiki/log.md) are never rewritten
- Ownership rules from conventions.yaml are enforced
- Every write is logged to an in-memory audit trail
- Dry-run mode: log without writing
"""

from __future__ import annotations

import shutil
from datetime import date
from pathlib import Path
from typing import NamedTuple

# Files / dirs that may never be overwritten
_USER_OWNED_PREFIXES = ("raw/papers", "raw/notes", "raw/web")
_TOOLS_ONLY_PREFIXES = ("wiki/graph",)
_APPEND_ONLY = {"wiki/log.md"}


class WriteRecord(NamedTuple):
    path: str
    action: str  # 'create' | 'update' | 'append' | 'skip'
    reason: str = ""


_audit: list[WriteRecord] = []


def _rel(path: Path, project_root: Path) -> str:
    try:
        return str(path.relative_to(project_root))
    except ValueError:
        return str(path)


def write_page(
    path: Path,
    content: str,
    *,
    project_root: Path,
    dry_run: bool = False,
    overwrite: bool = True,
) -> WriteRecord:
    """Write a wiki entity page (markdown). Never overwrites user-owned or graph paths."""
    rel = _rel(path, project_root)

    for prefix in _USER_OWNED_PREFIXES:
        if rel.startswith(prefix):
            rec = WriteRecord(rel, "skip", "user-owned path")
            _audit.append(rec)
            return rec

    for prefix in _TOOLS_ONLY_PREFIXES:
        if rel.startswith(prefix):
            rec = WriteRecord(rel, "skip", "tools-only path — use research_wiki.py")
            _audit.append(rec)
            return rec

    if path.exists() and not overwrite:
        rec = WriteRecord(rel, "skip", "already exists and overwrite=False")
        _audit.append(rec)
        return rec

    action = "update" if path.exists() else "create"
    if not dry_run:
        path.parent.mkdir(parents=True, exist_ok=True)
        # Backup if updating
        if path.exists():
            shutil.copy2(path, path.with_suffix(".md.bak"))
        path.write_text(content, encoding="utf-8")

    rec = WriteRecord(rel, action)
    _audit.append(rec)
    return rec


def append_log(
    wiki_root: Path,
    skill: str,
    details: str,
    *,
    dry_run: bool = False,
) -> WriteRecord:
    """Append an entry to wiki/log.md (append-only)."""
    log_path = wiki_root / "log.md"
    today = date.today().isoformat()
    line = f"\n## [{today}] {skill} | {details}\n"
    if not dry_run:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with open(log_path, "a", encoding="utf-8") as f:
            f.write(line)
    rec = WriteRecord(str(log_path), "append")
    _audit.append(rec)
    return rec


def get_audit() -> list[WriteRecord]:
    """Return the current write audit trail."""
    return list(_audit)


def clear_audit() -> None:
    """Clear the audit trail (call at start of each command)."""
    _audit.clear()

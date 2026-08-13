"""Prompt assembler — builds LLM messages for each Phase 1 command.

Pattern:
  system  = runtime contract summary + skill spec
  user    = task-specific context (wiki state, raw input, user query)

The assembled message list is passed to llm.adapter.chat().
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from . import skill_loader

# Runtime contract summary — injected into every system prompt
_RUNTIME_CONTRACT = """
You are the gowiki agent — a CLI-driven knowledge wiki assistant.

HARD RULES (from runtime/schema/):
1. raw/{papers,notes,web} are user-owned, read-only. Never suggest overwriting them.
2. wiki/graph/ must only be modified via `gowiki` tool calls (research_wiki.py commands).
3. wiki/log.md is append-only. Never rewrite.
4. Every forward wikilink [[slug]] requires a simultaneous reverse link (per xref.yaml).
5. User-facing flags are user-owned. Ask before changing defaults.

FILESYSTEM CONTRACT:
- wiki/{papers,concepts,topics,methods,people,foundations,ideas,Summary}/ — entity pages
- wiki/graph/edges.jsonl — typed semantic edges
- wiki/graph/citations.jsonl — citation graph
- wiki/index.md — auto-generated catalog
- wiki/log.md — append-only audit trail
- raw/{papers,notes,web}/ — read-only user input
- raw/discovered/ — skill-writable shortlist from discover
- raw/tmp/ — skill-writable transient files

OUTPUT FORMAT:
Respond with structured JSON unless the user asks for prose.
For edit plans: return {"plan": [...], "impacted": [...]}
For ingest: return {"pages": [...], "edges": [...]}
For ask: return {"answer": "...", "sources": [...], "gaps": [...]}
""".strip()


def build_messages(
    skill_name: str,
    user_content: str,
    *,
    extra_context: str = "",
    skills_root: Path | None = None,
) -> list[dict[str, str]]:
    """Build the message list for a skill invocation.

    Args:
        skill_name: Name of the skill (e.g. 'ingest', 'ask', 'check').
        user_content: The user-facing task description or query.
        extra_context: Additional context (wiki state, raw input, etc.).
        skills_root: Override skills directory.

    Returns:
        List of {"role": ..., "content": ...} dicts.
    """
    try:
        skill_spec = skill_loader.load(skill_name, skills_root=skills_root)
    except FileNotFoundError:
        skill_spec = f"# /{skill_name}\nNo skill spec found."

    system = f"{_RUNTIME_CONTRACT}\n\n---\n\n## Skill: /{skill_name}\n\n{skill_spec}"
    if extra_context:
        system += f"\n\n---\n\n## Context\n\n{extra_context}"

    return [
        {"role": "system", "content": system},
        {"role": "user", "content": user_content},
    ]


def build_repair_prompt(
    original_response: str,
    error: str,
    expected_schema: dict[str, Any] | None = None,
) -> list[dict[str, str]]:
    """Build a repair prompt when structured extraction fails."""
    schema_hint = ""
    if expected_schema:
        import json
        schema_hint = f"\n\nExpected JSON schema:\n```json\n{json.dumps(expected_schema, indent=2)}\n```"
    return [
        {"role": "user", "content": (
            f"Your previous response could not be parsed as JSON.\n"
            f"Error: {error}\n"
            f"Original response:\n{original_response}{schema_hint}\n\n"
            "Please output only valid JSON, with no prose or markdown fences."
        )},
    ]

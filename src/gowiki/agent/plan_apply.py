"""Plan/Apply pattern for edit operations.

Flow:
  1. plan(context)  → EditPlan (list of EditStep)
  2. preview(plan)  → human-readable diff list
  3. apply(plan)    → apply steps with safe_write, log audit trail
  4. rollback(plan) → restore .bak files if something went wrong

This keeps all LLM-driven edits non-destructive and auditable.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .safe_write import write_page, append_log, WriteRecord


@dataclass
class EditStep:
    """A single atomic edit step."""
    kind: str                    # 'create_page' | 'update_frontmatter' | 'append_section' | 'add_edge'
    target: str                  # relative path (wiki/papers/foo.md) or edge id
    content: str = ""            # new content or section text
    field: str = ""              # for update_frontmatter: field name
    value: Any = None            # for update_frontmatter: new value
    reason: str = ""             # human-readable justification


@dataclass
class EditPlan:
    """A complete edit plan produced by the LLM."""
    skill: str
    description: str
    steps: list[EditStep] = field(default_factory=list)
    impacted: list[str] = field(default_factory=list)

    @classmethod
    def from_llm_response(cls, skill: str, raw: dict[str, Any]) -> "EditPlan":
        """Parse an LLM-produced plan dict into an EditPlan."""
        steps = []
        for s in raw.get("plan", []):
            steps.append(EditStep(
                kind=s.get("kind", ""),
                target=s.get("target", ""),
                content=s.get("content", ""),
                field=s.get("field", ""),
                value=s.get("value"),
                reason=s.get("reason", ""),
            ))
        return cls(
            skill=skill,
            description=raw.get("description", ""),
            steps=steps,
            impacted=raw.get("impacted", []),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "skill": self.skill,
            "description": self.description,
            "impacted": self.impacted,
            "plan": [
                {"kind": s.kind, "target": s.target, "content": s.content[:200] + "..."
                 if len(s.content) > 200 else s.content,
                 "field": s.field, "value": s.value, "reason": s.reason}
                for s in self.steps
            ],
        }


def preview(plan: EditPlan) -> str:
    """Render a human-readable preview of the plan."""
    lines = [f"Edit plan: {plan.description}", f"  {len(plan.steps)} step(s), {len(plan.impacted)} impacted file(s)", ""]
    for i, step in enumerate(plan.steps, 1):
        lines.append(f"  [{i}] {step.kind} → {step.target}")
        if step.reason:
            lines.append(f"      reason: {step.reason}")
    return "\n".join(lines)


def apply(
    plan: EditPlan,
    *,
    project_root: Path,
    wiki_root: Path,
    dry_run: bool = False,
) -> list[WriteRecord]:
    """Apply all steps in the plan. Returns list of WriteRecords."""
    records: list[WriteRecord] = []
    for step in plan.steps:
        if step.kind == "create_page":
            path = project_root / step.target
            rec = write_page(path, step.content, project_root=project_root, dry_run=dry_run)
            records.append(rec)
        elif step.kind == "update_frontmatter":
            path = project_root / step.target
            if path.exists():
                content = path.read_text(encoding="utf-8")
                # Simple frontmatter field update
                import re
                pattern = re.compile(rf"^({re.escape(step.field)}:\s*)(.*)$", re.MULTILINE)
                if pattern.search(content):
                    new_content = pattern.sub(rf"\g<1>{step.value}", content)
                else:
                    # Append to frontmatter
                    new_content = re.sub(
                        r"^---\s*\n(.*?)\n---",
                        lambda m: f"---\n{m.group(1)}\n{step.field}: {step.value}\n---",
                        content, flags=re.DOTALL
                    )
                rec = write_page(path, new_content, project_root=project_root, dry_run=dry_run)
                records.append(rec)
        elif step.kind == "append_section":
            path = project_root / step.target
            if path.exists():
                content = path.read_text(encoding="utf-8")
                new_content = content.rstrip() + f"\n\n{step.content}\n"
                rec = write_page(path, new_content, project_root=project_root, dry_run=dry_run)
                records.append(rec)

    # Log the apply
    verb = "dry-run" if dry_run else "apply"
    append_log(
        wiki_root, plan.skill,
        f"{verb} | {plan.description} | {len(plan.steps)} steps",
        dry_run=dry_run,
    )
    return records

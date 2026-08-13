---
description: edit — LLM-planned wiki edits with plan/apply safety pattern
---

# Edit Skill

Covers: `gowiki edit "description" [--plan] [--dry-run]`

## Purpose

`gowiki edit` applies structured, LLM-planned modifications to the wiki. Rather than directly generating file content, it uses a Plan/Apply pattern that requires explicit human confirmation before any writes occur. This prevents accidental mass edits and ensures the user understands what will change before it happens.

## Inputs / Outputs

**Inputs**:
- `description` (positional, required) — natural-language description of the desired edit, e.g.:
  - `"Add importance score 4 to all GNN papers"`
  - `"Create a concept page for 'sparse attention'"`
  - `"Link arxiv-2301-12345 to concept multi-head-attention"`
- `--plan` — generate and display the edit plan only; do not apply
- `--dry-run` — show what would be written (file previews) without writing; log entry is still written
- `--yes` / `-y` — skip confirmation prompt and apply immediately (use with care)

**Outputs**:
- `wiki/` files created or modified per the edit plan
- `wiki/log.md` — edit event appended (always, even for `--dry-run`)
- `.bak` backup files created before any update

**Does NOT output**:
- `raw/` files
- `wiki/graph/edges.jsonl` directly — edge changes must go through the `create_edge` plan step (see below)

## Plan / Apply Pattern

```
gowiki edit "description"
       │
       ▼
  LLM generates EditPlan JSON
       │
       ▼
  Display plan to user
       │
  ┌────┴────────────────┐
  │  --plan flag?       │ yes → print plan, exit 0
  └────┬────────────────┘
       │ no
       ▼
  Show file previews (--dry-run stops here after showing previews)
       │
       ▼
  Prompt: "Apply this plan? [y/N]"  (skipped with --yes)
       │
       ▼
  Apply: write files, append edges, update log
```

## Mode Details

### `--plan` mode

- Calls LLM to generate `EditPlan` JSON
- Prints the plan in a human-readable table (step index, kind, target, reason)
- Does **not** write any files (not even `.bak`)
- Does **not** write to `wiki/log.md`
- Exit code 0 always

### `--dry-run` mode

- Calls LLM to generate `EditPlan` JSON
- Shows plan table
- Renders a preview of each would-be file change (diff-style or full file preview)
- Does **not** write wiki content files
- Does **not** create `.bak` files
- **Does** append a `dry-run` event to `wiki/log.md`
- Exit code 0 always

### Default (interactive) mode

- Calls LLM to generate `EditPlan` JSON
- Shows plan table
- Shows file previews
- Prompts: `Apply this plan? [y/N]`
- On `y`: applies all steps, creates `.bak` files, appends to log
- On `N` / Ctrl-C: aborts with no writes

## LLM EditPlan Schema

The LLM produces an `EditPlan` JSON object via `gowiki.llm.adapter.chat()`:

```json
{
  "description": "Human-readable summary of what this plan does",
  "plan": [
    {
      "kind": "create_page",
      "target": "wiki/concepts/sparse-attention.md",
      "content": "---\ntitle: Sparse Attention\n...\n---\n\n# Sparse Attention\n...",
      "reason": "Concept page does not exist; referenced by arxiv-2004-05150"
    },
    {
      "kind": "update_frontmatter",
      "target": "wiki/papers/arxiv-2301-12345.md",
      "field": "importance",
      "value": 4,
      "reason": "Highly cited paper; importance was unset"
    },
    {
      "kind": "append_section",
      "target": "wiki/concepts/attention.md",
      "section_heading": "## Related Concepts",
      "content": "- [[sparse-attention]]\n- [[linear-attention]]",
      "reason": "Linking new sparse-attention concept into the attention concept page"
    },
    {
      "kind": "create_edge",
      "from": "arxiv-2301-12345",
      "to": "sparse-attention",
      "edge_type": "introduces_concept",
      "weight": 0.9,
      "reason": "Paper introduces sparse attention mechanism"
    },
    {
      "kind": "replace_section",
      "target": "wiki/papers/arxiv-2301-12345.md",
      "section_heading": "## Summary",
      "content": "Updated summary prose...",
      "reason": "Summary was too brief"
    }
  ],
  "impacted": [
    "wiki/concepts/sparse-attention.md",
    "wiki/papers/arxiv-2301-12345.md",
    "wiki/concepts/attention.md",
    "wiki/graph/edges.jsonl"
  ]
}
```

### Plan Step Kinds

| Kind | Description | Fields |
|------|-------------|--------|
| `create_page` | Create a new wiki page | `target`, `content`, `reason` |
| `update_frontmatter` | Change a single frontmatter field | `target`, `field`, `value`, `reason` |
| `append_section` | Append content after an existing section heading | `target`, `section_heading`, `content`, `reason` |
| `replace_section` | Replace content of a named section | `target`, `section_heading`, `content`, `reason` |
| `create_edge` | Add edge to `edges.jsonl` (forward + reverse) | `from`, `to`, `edge_type`, `weight`, `reason` |
| `delete_page` | Delete a wiki page (high-risk, requires explicit description) | `target`, `reason` |

**`delete_page` requires double confirmation**: the prompt is `This will delete wiki/..., type "delete" to confirm:`.

### LLM Context for EditPlan Generation

The LLM is given:
1. The user's description
2. Full content of any pages referenced in the description (resolved by slug or keyword search)
3. Entity schema from `entities.yaml`
4. Edge schema from `edges.yaml`
5. Instruction to produce minimal, surgical edits — avoid creating pages that don't exist unless the description explicitly requests creation

**Prompt**:
```
You are a wiki editor. Given this request: "{description}"

Relevant wiki pages:
{page_contents}

Produce a minimal EditPlan JSON to fulfill the request.
Only create new pages if explicitly requested.
Prefer update_frontmatter and append_section over create_page where possible.
All targets must be valid wiki paths under wiki/.
```

## Apply Logic

For each plan step (in order):

1. **`create_page`**:
   - Check target does not already exist; abort step if it does (unless `--force`)
   - Validate frontmatter passes `gowiki check` schema
   - Write file

2. **`update_frontmatter`**:
   - Read existing file
   - Create `.bak` copy
   - Update specified field in YAML frontmatter
   - Validate new frontmatter
   - Write file

3. **`append_section`**:
   - Read existing file
   - Create `.bak` copy
   - Find section heading; if absent, append heading + content at end of file
   - Write file

4. **`replace_section`**:
   - Read existing file
   - Create `.bak` copy
   - Find section heading and replace body until next `##` heading
   - Write file

5. **`create_edge`**:
   - Validate `from` and `to` slugs exist in wiki
   - Append forward + reverse edges to `edges.jsonl`
   - No `.bak` needed (append-only file)

6. **`delete_page`**:
   - Require explicit double confirmation
   - Create `.bak` before deletion
   - Remove dangling edges referencing deleted slug from `edges.jsonl`

### Atomicity

Steps are applied sequentially. If any step fails mid-plan:
- Already-applied steps are **not** rolled back (no transaction rollback)
- Failure is reported with the step index that failed
- `.bak` files can be used to manually recover

## Safety Rules

1. **Never auto-apply without confirmation** unless `--yes` is explicitly passed
2. `--dry-run` always writes a log entry but never writes wiki files
3. A `.bak` copy is created before every `update_frontmatter`, `append_section`, and `replace_section`
4. `delete_page` requires `"delete"` typed explicitly
5. The plan must not contain targets outside `wiki/` (no `raw/`, no `.env`, no system paths)
6. If the plan contains >20 steps, warn: `Large plan (N steps). Review carefully.` and require confirmation even with `--yes`

## Log Entry Format

Each edit appended to `wiki/log.md`:

```markdown
## Edit — 2024-01-15T14:30:22

**Description**: Add importance score 4 to all GNN papers
**Mode**: applied | dry-run
**Steps**: 5
**Impacted**: wiki/papers/arxiv-2301-12345.md, wiki/papers/arxiv-2302-00001.md, ...
```

## Acceptance Criteria

| Criterion | Expected Outcome |
|-----------|-----------------|
| `--plan` produces plan without writing | No files modified, plan printed |
| `--dry-run` shows preview without writing wiki files | Log entry written, no wiki page changes |
| Interactive mode requires `y` confirmation | Aborting at prompt leaves wiki unchanged |
| `.bak` created before every update | `.bak` file present alongside every modified page |
| `create_edge` writes forward + reverse | Both directions in `edges.jsonl` |
| `delete_page` requires typed confirmation | Without typing "delete", deletion aborted |
| >20 steps triggers extra warning | Warning shown regardless of `--yes` |
| Produced pages pass `gowiki check` | No critical errors introduced by edit |
| Plan targets outside `wiki/` rejected | Error before apply: "Invalid target path" |

## LLM Agent Instructions

When running `gowiki edit` on behalf of a user:

1. Always use `--plan` first to show the plan to the user before proposing to apply
2. Summarize the plan in plain language before showing the JSON table
3. After applying, run `gowiki check` to verify the edit introduced no integrity errors
4. If the user's description is ambiguous (e.g. "update all papers"), ask for clarification before generating the plan
5. Never pass `--yes` without the user explicitly saying to apply without confirmation
6. If edit introduces new concept slugs that don't exist, note that `create_page` steps will be included in the plan

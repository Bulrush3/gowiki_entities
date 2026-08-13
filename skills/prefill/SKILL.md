---
description: prefill — populate a fresh wiki with seed pages for a research domain
---

# Prefill Skill

Covers: `gowiki prefill [domain]`

## Purpose

`gowiki prefill` bootstraps a new wiki with a coherent set of seed pages for a given research domain. Rather than starting from zero, prefill generates foundational concept pages, a domain Summary page, and a stub topic graph that subsequent `ingest` and `discover` runs can extend.

Prefill is a one-shot initialization aid, not a recurring workflow. It should be run once on a fresh wiki (or a wiki whose `wiki/` dirs are empty) to establish the initial structure.

## Inputs / Outputs

**Inputs**:
- `domain` (positional, optional) — natural-language research domain description, e.g. `"graph neural networks"`, `"mechanistic interpretability"`. If omitted, gowiki prompts interactively.
- `.env` — must contain `LLM_BASE_URL`, `LLM_API_KEY`, `LLM_MODEL`
- `runtime/schema/entities.yaml` — entity type definitions used for page frontmatter

**Outputs**:
- `wiki/Summary/{domain-slug}.md` — top-level domain summary page
- `wiki/topics/{slug}.md` — one page per top-level topic identified by LLM (typically 4–8 topics)
- `wiki/concepts/{slug}.md` — one page per core concept identified by LLM (typically 8–16 concepts)
- `wiki/foundations/{slug}.md` — one page per foundational reference (seminal papers, textbooks)
- `wiki/graph/edges.jsonl` — initial edges connecting the seed pages
- `wiki/index.md` — updated with domain section

**Does NOT output**:
- `wiki/papers/` pages — prefill does not ingest actual papers (use `gowiki ingest` for that)
- `raw/` files — prefill writes only to `wiki/`

## Workflow

### Step 1 — Domain Normalization

1. Accept `domain` argument or prompt user
2. Normalize to a URL-safe slug: lowercase, spaces→hyphens, strip special chars
3. Check `wiki/Summary/{slug}.md` — if it already exists, warn and ask: `Overwrite? [y/N]`
4. If wiki dirs are non-empty, warn: `Wiki is not empty. Prefill adds to existing content.`

### Step 2 — Domain Decomposition (LLM Call 1)

Send a structured prompt to the LLM requesting a domain map:

```
You are a research wiki architect. For the domain: "{domain}"

Return a JSON object with:
{
  "domain_title": "...",
  "summary": "2-3 sentence overview",
  "topics": [{"title": "...", "slug": "...", "description": "..."}],  // 4-8 items
  "concepts": [{"title": "...", "slug": "...", "definition": "...", "related_topics": [...]}],  // 8-16 items
  "foundations": [{"title": "...", "slug": "...", "type": "paper|book|survey", "description": "..."}],  // 3-6 items
  "edges": [{"from": "slug", "to": "slug", "type": "edge_type"}]
}

Edge types: builds_on, same_problem_as, introduces_concept, uses_concept, related_to
```

Validate JSON structure. On parse failure: retry once with a stricter prompt. After two failures: abort with error.

### Step 3 — Page Generation (LLM Call 2, batched)

For each entity in topics + concepts + foundations, generate a full wiki page.

Each page request includes:
- Entity metadata from Step 2 output
- The `entities.yaml` schema for the entity type
- Instruction to produce valid YAML frontmatter + Markdown body

Page template per entity type:

**Topic page** (`wiki/topics/{slug}.md`):
```markdown
---
title: "{title}"
entity_type: topic
domain: "{domain-slug}"
tags: []
created: "{ISO date}"
---

# {title}

{description}

## Key Concepts

## Related Topics

## Open Problems
```

**Concept page** (`wiki/concepts/{slug}.md`):
```markdown
---
title: "{title}"
entity_type: concept
domain: "{domain-slug}"
tags: []
tldr: "{one-line definition}"
created: "{ISO date}"
---

# {title}

{definition}

## Formal Definition

## Examples

## Related Concepts
```

**Foundation page** (`wiki/foundations/{slug}.md`):
```markdown
---
title: "{title}"
entity_type: foundation
foundation_type: "{paper|book|survey}"
domain: "{domain-slug}"
tags: []
created: "{ISO date}"
---

# {title}

{description}

## Key Contributions

## Relevance to {domain_title}
```

### Step 4 — Summary Page

Generate `wiki/Summary/{domain-slug}.md`:
```markdown
---
title: "{domain_title}"
entity_type: summary
domain: "{domain-slug}"
created: "{ISO date}"
---

# {domain_title}

{summary}

## Topics

{bullet list of [[topic-slug]] links}

## Foundational References

{bullet list of [[foundation-slug]] links}

## Notes
```

### Step 5 — Index Rebuild

Run `gowiki rebuild-index` as a subprocess to update `wiki/index.md` with new pages.

```python
import subprocess
result = subprocess.run(["gowiki", "rebuild-index"], capture_output=True, text=True)
if result.returncode != 0:
    print(f"Warning: rebuild-index failed: {result.stderr}")
```

### Step 6 — Summary Output

Print a table:
```
Prefill complete for domain: {domain_title}
  Topics created:     N
  Concepts created:   N
  Foundations created: N
  Edges written:      N
  Index updated:      wiki/index.md
```

## Constraints

- **LLM calls only**: No arXiv or external API calls during prefill
- **No paper ingestion**: `wiki/papers/` is untouched
- **Idempotent by default**: Re-running without `--overwrite` skips existing pages
- **Max pages**: Total pages created ≤ 50 per prefill run (prevent runaway generation)
- **Schema compliance**: All generated frontmatter must pass `gowiki check` validation before write

## Error Handling

| Error | Behavior |
|-------|----------|
| LLM JSON parse failure (attempt 1) | Retry with stricter system prompt |
| LLM JSON parse failure (attempt 2) | Abort, print raw LLM response for debugging |
| Page write fails (disk error) | Log error, continue with remaining pages, report at end |
| `rebuild-index` fails | Warn, do not abort — pages are already written |
| Domain already exists | Prompt overwrite or abort |

## Acceptance Criteria

| Criterion | Expected Outcome |
|-----------|-----------------|
| `gowiki prefill "graph neural networks"` on empty wiki | Creates Summary + ≥4 topic + ≥8 concept pages |
| All generated pages pass `gowiki check` | Zero critical errors in check output |
| `wiki/papers/` untouched | No files created under `wiki/papers/` |
| `wiki/graph/edges.jsonl` populated | At least one edge per topic page |
| `wiki/index.md` updated | Domain section present in index |
| Re-run without `--overwrite` | No existing pages modified, skipped pages reported |
| LLM parse failure handled | Retry attempted, clear error message on second failure |

## LLM Agent Instructions

When running `gowiki prefill` on behalf of a user:

1. Confirm the domain string before proceeding — ambiguous domains should be clarified
2. After prefill completes, suggest: `gowiki discover --query "{domain}" --limit 20` to find real papers
3. After discovery, suggest: `gowiki ingest` on the discovered shortlist
4. Do not run prefill on a non-empty wiki without explicit user confirmation
5. If the user wants to expand an existing domain, use `gowiki edit` instead of prefill

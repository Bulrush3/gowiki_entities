---
description: ingest — process sources into structured wiki pages with graph edges
---

# Ingest Skill

Covers: `gowiki ingest [sources...]`

## Purpose

`gowiki ingest` takes raw source material — arXiv IDs, discovered JSON shortlists, PDF files, or plain text/Markdown files — and produces structured wiki pages with frontmatter, body prose, and graph edges. It is the primary mechanism for growing `wiki/papers/` and updating the concept/topic graph.

## Inputs / Outputs

**Inputs** (one or more of):
- **arXiv IDs**: `2301.12345`, `arxiv:2301.12345`, or full URL `https://arxiv.org/abs/2301.12345`
- **Discover JSON**: path to a `raw/discovered/arxiv-{timestamp}.json` file (batch ingest of shortlist)
- **PDF files**: path to a local `.pdf` file (text extracted via `pdfminer` or `pdfplumber`)
- **Text/Markdown files**: path to a `.txt` or `.md` file

**Outputs**:
- `wiki/papers/{slug}.md` — one page per ingested source
- `wiki/concepts/{slug}.md` — new concepts created or updated (key_papers appended)
- `wiki/methods/{slug}.md` — new methods created or updated (key_papers appended)
- `wiki/people/{slug}.md` — author pages created (only when paper importance ≥ 4, requires arXiv ID)
- `wiki/graph/edges.jsonl` — new edges appended
- `wiki/graph/citations.jsonl` — bibliographic links to already-ingested papers
- `wiki/topics/*.md` — existing topic pages updated with paper link if tags match
- `wiki/log.md` — ingest event appended

**Does NOT output**:
- `raw/` files (those are inputs, not outputs)
- Modifications to `wiki/Summary/` pages (use `gowiki edit` for that)

## Dedup Policy

Before processing any source, check for an existing wiki page:

1. For arXiv IDs: check `wiki/papers/{arxiv-slug}.md` where slug = `arxiv-{id}` (e.g. `arxiv-2301-12345`)
2. For PDF/text: compute MD5 of file content; check `wiki/papers/` frontmatter for `source_hash: {md5}`
3. If a page already exists:
   - Print: `Skipping {slug} — already ingested (wiki/papers/{slug}.md)`
   - Do not re-fetch, re-process, or overwrite
4. Override: `--force` flag bypasses dedup and re-ingests

## Structured LLM Response Schema

The LLM is called via `gowiki.llm.adapter.chat()` with the OpenAI-compatible API. A single call per source produces a JSON object:

```json
{
  "frontmatter": {
    "title": "string — full paper title",
    "entity_type": "paper",
    "slug": "string — url-safe, e.g. arxiv-2301-12345",
    "arxiv_id": "string or null",
    "authors": ["string"],
    "year": "integer",
    "venue": "string or null",
    "tldr": "string — one sentence ≤ 120 chars",
    "importance": "integer 1–5",
    "tags": ["string"],
    "concepts": ["slug — existing or new concept slugs"],
    "methods": ["slug — existing or new method slugs"],
    "source_hash": "string — MD5 of source content, or null for arXiv"
  },
  "body": {
    "summary": "string — 2-4 paragraph Markdown prose summary",
    "contributions": ["string — bullet items"],
    "limitations": ["string — bullet items"],
    "related_work_notes": "string — Markdown, may be empty"
  },
  "concepts": [
    {
      "slug": "string — url-safe",
      "title": "string",
      "definition": "string — 1-3 sentence definition"
    }
  ],
  "methods": [
    {
      "slug": "string — url-safe",
      "title": "string",
      "description": "string — what this method does, 1-3 sentences"
    }
  ],
  "edges": [
    {
      "from": "slug",
      "to": "slug",
      "type": "edge_type",
      "confidence": "high|medium|low",
      "evidence": "string — quote or rationale from the paper"
    }
  ]
}
```

**`concepts` field**: List novel or domain-specific concepts this paper introduces or heavily relies on.
Do NOT list well-known foundations (transformer, attention, etc.) — only paper-specific ideas.
Each concept will become a page in `wiki/concepts/`.
If no new concepts, return `"concepts": []`.

**Validation**: After JSON parse, validate:
- `frontmatter.entity_type` == `"paper"`
- `frontmatter.importance` in 1..5
- `frontmatter.tldr` ≤ 120 chars
- All edge `type` values are from the allowed set
- All edge `from`/`to` slugs are non-empty strings

If validation fails: treat as parse failure (see error handling).

## Edge Types

| Type | Direction | Meaning |
|------|-----------|---------|
| `builds_on` | paper → paper | This paper extends or applies prior work |
| `same_problem_as` | paper ↔ paper | Both papers address the same research problem |
| `introduces_concept` | paper → concept | This paper is the origin of this concept |
| `uses_concept` | paper → concept | This paper employs an existing concept |
| `uses_method` | paper → method | This paper uses a particular method |
| `related_to` | any ↔ any | General weak relationship (fallback) |

**Weight guidance**:
- `builds_on` + direct extension: 0.8–1.0
- `builds_on` + loose inspiration: 0.4–0.6
- `same_problem_as`: 0.6–0.9 depending on overlap
- `introduces_concept` / `uses_concept`: 0.7–1.0 (these are definitional)

## xref Rules

Cross-references must be written simultaneously in both directions:

1. **Forward edge written**: `wiki/graph/edges.jsonl` receives `{from: A, to: B, type: T}`
2. **Reverse edge written immediately**: `wiki/graph/edges.jsonl` also receives `{from: B, to: A, type: reverse(T)}`

Reverse type mapping:
| Forward | Reverse |
|---------|---------|
| `builds_on` | `is_built_upon_by` |
| `introduces_concept` | `is_introduced_by` |
| `uses_concept` | `is_used_by` |
| `uses_method` | `is_used_by` |
| `same_problem_as` | `same_problem_as` (symmetric) |
| `related_to` | `related_to` (symmetric) |

Additionally, for each `concepts` and `methods` slug in frontmatter:
- If `wiki/concepts/{slug}.md` exists: append `[[{paper-slug}]]` to its "Papers" section
- If `wiki/concepts/{slug}.md` does not exist: create a minimal stub page and log a warning

xref writes are performed via `gowiki.tools.research_wiki` as a subprocess call to ensure index consistency:

```python
import subprocess
result = subprocess.run(
    ["python", "-m", "gowiki.tools.research_wiki", "write-xref",
     "--from", from_slug, "--to", to_slug, "--type", edge_type],
    capture_output=True, text=True
)
```

## Error Handling

| Error | Behavior |
|-------|----------|
| arXiv 404 / rate limit | Log warning, skip source, continue batch |
| arXiv network timeout (>15s) | Retry once after 5s; if still fails, skip and log |
| PDF text extraction failure | Log error with filename, skip source |
| LLM JSON parse failure (attempt 1) | Retry once with explicit JSON-only system prompt |
| LLM JSON parse failure (attempt 2) | Skip source, write error to `wiki/log.md`, continue batch |
| LLM validation failure | Same as parse failure — retry once, then skip |
| Disk write failure | Abort current source, log error, continue batch |
| Concept stub creation failure | Warn but do not abort ingest of parent paper |

At end of batch, print a summary:
```
Ingest complete: 8 succeeded, 1 skipped (dedup), 1 failed (LLM parse)
See wiki/log.md for details.
```

## Acceptance Criteria

| Criterion | Expected Outcome |
|-----------|-----------------|
| `gowiki ingest 2301.12345` on new paper | `wiki/papers/arxiv-2301-12345.md` created with valid frontmatter |
| Re-running same arXiv ID | Skipped with dedup message, no file modified |
| `--force` on existing paper | Page re-generated and overwritten |
| Edges written | `wiki/graph/edges.jsonl` contains forward + reverse entries |
| Concept xrefs | Referenced concepts have paper slug in their body |
| Invalid arXiv ID | Graceful skip with error message, batch continues |
| LLM parse fail twice | Source skipped, error in `wiki/log.md`, batch continues |
| Discover JSON input | All non-deduped items in JSON processed in order |
| All produced pages pass `gowiki check` | Zero critical errors (no missing required fields) |

## LLM Agent Instructions

When running `gowiki ingest` on behalf of a user:

1. After ingest, always run `gowiki check` to surface any validation errors in new pages
2. For batch ingest from a discover JSON, report how many items were skipped (dedup) vs. ingested vs. failed
3. Do not re-ingest without `--force` unless the user explicitly requests it
4. If concept stubs were created, mention them and suggest the user flesh them out with `gowiki edit`
5. After large ingest batches (>10 papers), suggest running `gowiki rebuild-index` to update the index

## Output Requirements

CRITICAL: Always return top-level "concepts" and "methods" arrays (never empty unless truly none exist).
Each concept MUST have slug + title + definition.
Each method MUST have slug + title + description.
Do NOT put concept/method objects inside frontmatter — frontmatter.concepts is slug-only list.
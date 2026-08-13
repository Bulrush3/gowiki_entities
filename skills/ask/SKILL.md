---
description: ask — wiki-grounded question answering with gap detection
---

# Ask Skill

Covers: `gowiki ask "query"`

## Purpose

`gowiki ask` answers research questions using only the content of the local wiki. It is wiki-grounded retrieval, NOT a direct LLM answer from training data. The LLM's role is synthesis, not knowledge generation — it may only use information present in the retrieved wiki pages.

If the wiki does not contain enough information to answer, `ask` identifies the gaps and suggests concrete `gowiki discover` or `gowiki ingest` commands to fill them.

## Inputs / Outputs

**Inputs**:
- `query` (positional, required) — natural-language research question
- `--top N` (optional, default 8) — max pages to include in LLM context
- `--expand-graph` (optional, default true) — include graph neighbors of retrieved pages
- `--json` (optional) — output answer as JSON instead of pretty prose

**Outputs** (console):
- **Answer**: prose response grounded in wiki content
- **Sources**: list of wiki page slugs used in the answer
- **Gaps**: list of identified knowledge gaps
- **Suggestions**: concrete CLI commands to address gaps

**Does NOT write**:
- Nothing written to `wiki/` or `raw/`
- `ask` is a pure read operation

## Workflow

### Step 1 — Keyword Extraction

Extract search keywords from the user query using lightweight text processing (no LLM call at this step):

```python
import re
from gowiki.nlp import extract_keywords  # simple TF-IDF or spaCy noun chunks

keywords = extract_keywords(query, max_terms=8)
# e.g. "How does attention improve transformer efficiency?" →
#      ["attention", "transformer", "efficiency", "attention mechanism"]
```

If `gowiki.nlp` is unavailable, fall back to stopword-filtered unigrams + bigrams from the query string.

### Step 2 — Page Retrieval

Scan `wiki/` for pages matching extracted keywords. Matching is performed against:
- `title` (frontmatter field) — weight: 3.0
- `tags` (frontmatter field) — weight: 2.0
- `tldr` (frontmatter field) — weight: 2.0
- `concepts` (frontmatter field) — weight: 1.5
- First 500 chars of body — weight: 1.0

**Scoring**:
```
page_score = sum(weight * keyword_match_count for each field)
```

Select top `--top N` pages by score. If fewer than 3 pages match with score > 0, log: `Warning: sparse wiki coverage for this query`.

**Search paths** (all checked):
- `wiki/papers/*.md`
- `wiki/concepts/*.md`
- `wiki/topics/*.md`
- `wiki/methods/*.md`
- `wiki/people/*.md`
- `wiki/foundations/*.md`

### Step 3 — Graph Expansion

If `--expand-graph` is enabled (default):

1. Load `wiki/graph/edges.jsonl`
2. For each retrieved page, collect all adjacent nodes (1-hop neighbors)
3. Load neighbor pages from `wiki/`
4. Merge neighbors into context, prioritizing by edge weight (descending)
5. Cap total context pages at `--top N * 2` (e.g. 16 pages if N=8)

Graph expansion ensures that closely related pages (e.g. a concept page adjacent to a retrieved paper) are included even if their keyword scores are low.

### Step 4 — Context Assembly

Assemble a context string for the LLM from retrieved + expanded pages:

```
=== [1] wiki/papers/arxiv-2301-12345.md ===
Title: Attention Is All You Need
TL;DR: Introduces the Transformer architecture based entirely on attention mechanisms.
Tags: [attention, transformer, NLP]

{first 800 chars of body}

--- (edges: builds_on arxiv-1409-0473, introduces_concept multi-head-attention) ---
```

Truncate context to fit within the model's context window. Priority order for truncation:
1. Keep all frontmatter fields (title, tldr, tags) for all pages
2. Trim body prose of lower-scoring pages first
3. Never drop a page entirely if it has a direct keyword match

### Step 5 — LLM Synthesis

Single LLM call via `gowiki.llm.adapter.chat()`:

**System prompt**:
```
You are a research assistant for a curated wiki. Answer the user's question using ONLY
the wiki content provided below. Do not use your training data or general knowledge.

If the wiki content is insufficient, explicitly state what is missing.

Return JSON:
{
  "answer": "Markdown prose answer. Use [[slug]] to cite sources inline.",
  "sources": ["slug1", "slug2"],
  "gaps": ["description of missing info 1", "description of missing info 2"],
  "confidence": "high|medium|low"
}

confidence = "high" if wiki fully answers the question
confidence = "medium" if wiki partially answers
confidence = "low" if wiki has minimal relevant content
```

**User message**:
```
Question: {query}

Wiki Context:
{assembled_context}
```

### Step 6 — Output

**Pretty output** (default):

```
Answer (confidence: high)
─────────────────────────
Multi-head attention [[arxiv-1706-03762]] works by projecting queries, keys, and
values into multiple subspaces, computing attention independently in each, then
concatenating the results [[concept-multi-head-attention]].

Sources
───────
  • wiki/papers/arxiv-1706-03762.md  — Attention Is All You Need
  • wiki/concepts/multi-head-attention.md

Gaps
────
  • No wiki pages cover linear attention approximations
  • Efficiency comparison data not present in wiki

Suggestions
───────────
  gowiki discover --query "linear attention efficient transformers" --limit 15
  gowiki discover --query "attention complexity reduction" --limit 10
```

**JSON output** (`--json`):
```json
{
  "query": "...",
  "answer": "...",
  "sources": ["arxiv-1706-03762", "multi-head-attention"],
  "gaps": ["..."],
  "confidence": "high",
  "suggestions": ["gowiki discover --query \"...\" --limit 15"]
}
```

### Suggestion Generation

For each identified gap, generate a concrete CLI suggestion:
- Extract key terms from the gap description
- Format: `gowiki discover --query "{gap terms}" --limit {10 or 20}`
- If gap suggests a known paper exists: `gowiki ingest {arxiv_id}`
- Limit to 3 suggestions maximum (avoid overwhelming output)

## Constraints

- **No hallucination**: The LLM must not introduce facts not present in the wiki context. The system prompt enforces this.
- **Source verification**: Every slug in `"sources"` must correspond to an actual file in `wiki/`. Validate before output; remove invalid slugs.
- **No wiki writes**: `ask` is read-only. No files are created or modified.
- **No network calls**: `ask` does not query arXiv, Semantic Scholar, or any external API. It uses only local wiki content.

## Error Handling

| Error | Behavior |
|-------|----------|
| Empty wiki | Print "Wiki is empty. Run `gowiki prefill` or `gowiki ingest` first." |
| Zero keyword matches | Return low-confidence answer with all gaps filled, suggest discover |
| LLM JSON parse failure (attempt 1) | Retry with explicit JSON-only prompt |
| LLM JSON parse failure (attempt 2) | Return raw LLM text as answer, no structured sources/gaps |
| Invalid slug in LLM sources list | Silently remove from output; do not show broken links |

## Acceptance Criteria

| Criterion | Expected Outcome |
|-----------|-----------------|
| Answer is wiki-grounded | Every cited slug corresponds to a real `wiki/` file |
| Gaps are actionable | Each gap produces a concrete `gowiki discover` or `gowiki ingest` suggestion |
| No invented facts | Answer contains no claims not present in assembled context |
| Empty wiki handled | Clear error message with setup instructions |
| `--json` flag works | Valid JSON output with all required fields |
| Graph expansion improves recall | Neighbor pages included in context when expand-graph is on |
| Low-coverage query handled | confidence == "low", gaps listed, suggestions provided |

## LLM Agent Instructions

When running `gowiki ask` on behalf of a user:

1. After displaying the answer, explicitly point out identified gaps to the user
2. If confidence is "low", proactively offer to run the suggested `gowiki discover` commands
3. Do not supplement the wiki answer with your own training knowledge — respect the grounding constraint
4. If the user asks a follow-up question, run `gowiki ask` again rather than answering from memory
5. If the user wants to add missing knowledge: help them run `gowiki discover` → review → `gowiki ingest`

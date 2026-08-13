---
description: discover — search arXiv for papers relevant to the current wiki frontier
---

# Discover Skill

Covers: `gowiki discover --query TEXT --limit N`

## Purpose

`gowiki discover` searches arXiv for papers that are potentially relevant to the current wiki, ranks them by relevance using the LLM, deduplicates against already-ingested pages, and writes a shortlist JSON file to `raw/discovered/`. Discovery is a read-and-rank operation — it never writes to `wiki/` directly.

The transition from discover → ingest is always manual. The user reviews the shortlist and calls `gowiki ingest raw/discovered/arxiv-{timestamp}.json` to act on it.

**Scope**: arXiv only. This fork does not use Semantic Scholar or DeepXiv.

## Inputs / Outputs

**Inputs**:
- `--query TEXT` (required) — free-text search query sent to arXiv API
- `--limit N` (optional, default 20, max 100) — number of arXiv results to fetch before ranking
- `--categories CATS` (optional) — comma-separated arXiv category filter, e.g. `cs.LG,cs.AI`. Falls back to `ARXIV_CATEGORIES` env var, then no filter.
- `--top K` (optional, default 10) — number of papers to include in the output shortlist after ranking

**Outputs**:
- `raw/discovered/arxiv-{timestamp}.json` — ranked shortlist (≤ `--top K` items)
- Console: ranked table with score, title, arXiv ID, and keep/skip verdict

**Does NOT output**:
- Nothing written to `wiki/`
- No LLM-generated wiki pages

## Workflow

### Step 1 — arXiv Query

Query the arXiv API using the `arxiv` Python library:

```python
import arxiv

client = arxiv.Client()
search = arxiv.Search(
    query=query,
    max_results=limit,
    sort_by=arxiv.SortCriterion.Relevance,
    category_filter=categories or None
)
results = list(client.results(search))
```

Each result provides: `entry_id`, `title`, `authors`, `summary` (abstract), `published`, `categories`, `pdf_url`.

**Rate limiting**: Respect arXiv's 3-second delay between requests. The `arxiv` library handles this automatically; do not bypass it.

### Step 2 — Deduplication Against Existing Wiki

For each arXiv result, extract the normalized arXiv ID (strip version suffix, e.g. `v2`):

```python
arxiv_id = result.entry_id.split("/abs/")[-1].split("v")[0]  # e.g. "2301.12345"
slug = f"arxiv-{arxiv_id.replace('.', '-')}"                 # e.g. "arxiv-2301-12345"
```

Check `wiki/papers/{slug}.md`:
- If it exists → mark as `already_ingested: true` and exclude from LLM ranking
- If it does not exist → include in ranking pass

Report dedup count in console output.

### Step 3 — LLM Ranking Pass

Send the remaining (non-deduped) candidates to the LLM for relevance ranking.

**Context assembled for LLM**:
1. Current wiki frontier: titles and `tldr` values from all pages in `wiki/papers/` (truncated to 4000 tokens if necessary)
2. Current topic list: titles from `wiki/topics/`
3. Candidate papers: arXiv ID, title, abstract (truncated to 300 chars each)

**Prompt structure**:
```
You are a research wiki curator. Below is the current state of a research wiki.

=== Wiki Frontier (existing papers) ===
{frontier_summary}

=== Current Topics ===
{topics_list}

=== Candidate Papers (from arXiv) ===
{candidates_list}

For each candidate, score its relevance to the wiki frontier on a scale of 0.0 to 1.0.
Return JSON:
{
  "rankings": [
    {
      "arxiv_id": "...",
      "score": 0.0-1.0,
      "reasoning": "one sentence",
      "verdict": "keep" | "skip"
    }
  ]
}
Verdict "keep" if score ≥ 0.5, "skip" otherwise.
```

### Ranking Signals

The LLM evaluates candidates on:

| Signal | Weight | Description |
|--------|--------|-------------|
| Topical alignment | High | Paper topic matches existing wiki topics |
| Frontier extension | High | Paper cites or directly extends existing wiki papers |
| Concept overlap | Medium | Paper discusses concepts present in wiki |
| Recency | Low | More recent papers slightly preferred |
| Venue quality | Low | Tier-1 venues (NeurIPS, ICML, ICLR, etc.) slightly preferred |
| Novelty | Medium | Papers addressing gaps in the wiki preferred over redundant coverage |

### Step 4 — Write Shortlist JSON

Write the top-K papers (by score, verdict == "keep") to:

```
raw/discovered/arxiv-{timestamp}.json
```

Format:
```json
{
  "query": "original query text",
  "timestamp": "ISO 8601 datetime",
  "arxiv_categories": ["cs.LG"],
  "total_fetched": 20,
  "already_ingested": 3,
  "candidates_ranked": 17,
  "shortlist_count": 8,
  "papers": [
    {
      "arxiv_id": "2301.12345",
      "slug": "arxiv-2301-12345",
      "title": "...",
      "authors": ["Author A", "Author B"],
      "year": 2023,
      "abstract": "...",
      "relevance_score": 0.91,
      "reasoning": "...",
      "verdict": "keep",
      "pdf_url": "https://arxiv.org/pdf/2301.12345"
    }
  ]
}
```

Papers are ordered by `relevance_score` descending.

### Step 5 — Print Ranking Table

```
Discovered 20 papers for query: "graph neural networks"
  Already ingested (skipped): 3
  Candidates ranked: 17
  Shortlist (score ≥ 0.5): 8

Rank  Score  arXiv ID      Title
   1  0.91   2301.12345    A Generalization of Graph Neural Networks...
   2  0.87   2302.09876    Efficient Message Passing for Large Graphs...
   ...
   8  0.52   2211.00001    Survey of GNN Applications in Chemistry...

Skipped (score < 0.5): 9 papers

Shortlist written to: raw/discovered/arxiv-20240115T143022.json

Next step:
  gowiki ingest raw/discovered/arxiv-20240115T143022.json
```

## Dedup Logic (Detail)

1. At query time: check `wiki/papers/` for existing slugs matching fetched arXiv IDs
2. A paper is "already ingested" if `wiki/papers/arxiv-{normalized-id}.md` exists
3. Already-ingested papers are excluded from ranking and shortlist
4. They are reported in the summary count but not in the table or JSON
5. The shortlist JSON never contains already-ingested papers (no need to re-ingest them)

## Error Handling

| Error | Behavior |
|-------|----------|
| arXiv API timeout / network error | Retry once after 5s; if still fails, abort with message |
| Zero results from arXiv | Print "No results found for query: ..." and exit 0 |
| LLM ranking parse failure (attempt 1) | Retry with stricter prompt |
| LLM ranking parse failure (attempt 2) | Fall back to order-by-recency (skip LLM scoring), warn user |
| All candidates already ingested | Print "All results already in wiki." and exit 0 |
| `raw/discovered/` dir missing | Create it, then proceed |

## Acceptance Criteria

| Criterion | Expected Outcome |
|-----------|-----------------|
| `gowiki discover --query "attention mechanisms" --limit 10` | Fetches ≤10 arXiv results, ranks them, writes JSON |
| Already-ingested papers excluded from shortlist | Papers with existing `wiki/papers/` pages not in JSON |
| Shortlist JSON is valid | Parseable, all required fields present |
| Ranking table printed | Console output shows ranked table with scores |
| No `wiki/` files created | `wiki/` directory unchanged after discover |
| LLM fallback on parse failure | Order-by-recency used, warning displayed |
| `--top 5` flag | Shortlist contains ≤5 papers |

## LLM Agent Instructions

When running `gowiki discover` on behalf of a user:

1. After discover, show the ranking table and ask the user which papers to ingest
2. Do not auto-invoke `gowiki ingest` — the transition is always manual
3. If the user says "ingest all keep results", construct the `gowiki ingest {json_path}` command and confirm before running
4. Suggest re-running with different `--categories` or broader/narrower `--query` if results are poor
5. If the wiki is empty (no frontier), note that LLM ranking will be less accurate and suggest running `gowiki prefill` first

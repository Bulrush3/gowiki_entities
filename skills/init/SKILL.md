---
description: init — end-to-end wiki initialization for a new research topic
---

# Init Skill

Covers: `gowiki init [topic]`

## Purpose

`gowiki init` performs a full end-to-end wiki initialization for a new research topic. It orchestrates `prefill`, `discover`, and `ingest` sequentially in a single command, taking an empty wiki from zero to a populated, navigable knowledge base.

Init is designed for first-time setup of a topic wiki. It runs all steps serially (no parallel subagents, no git worktrees). The result is a coherent starting point for ongoing research with `discover`, `ask`, and `edit`.

## Inputs / Outputs

**Inputs**:
- `topic` (positional, optional) — research topic string, e.g. `"mechanistic interpretability"`. If omitted, gowiki prompts interactively.
- `--no-discover` — skip the arXiv discovery step (use prefill seed only)
- `--discover-limit N` (default 10) — number of arXiv papers to fetch during discovery
- `--no-ingest` — skip the ingest step (stop after discovery)
- `--yes` — skip all interactive confirmations (non-interactive mode)

**Outputs**:
- `wiki/Summary/{topic-slug}.md`
- `wiki/topics/*.md` (4–8 topic pages)
- `wiki/concepts/*.md` (8–16 concept pages)
- `wiki/foundations/*.md` (3–6 foundation pages)
- `wiki/papers/*.md` (N paper pages from ingest, N ≤ discover-limit)
- `wiki/graph/edges.jsonl` — populated with edges from prefill + ingest
- `wiki/index.md` — updated with all created pages
- `wiki/log.md` — init event appended
- `raw/discovered/arxiv-{timestamp}.json` — discovery shortlist (if discover runs)

## Workflow

### Step 1 — Pre-flight Checks

Before any work, verify:
1. Run `gowiki check-env` (quick, no LLM call) — fail fast if required vars missing
2. Verify `wiki/` directories exist (run `gowiki bootstrap` silently if not)
3. Check wiki is empty (or near-empty):
   - Count pages in `wiki/papers/`, `wiki/concepts/`, `wiki/topics/`
   - If any count > 0 and `--yes` not passed: prompt `Wiki is not empty (N pages found). Continue? [y/N]`

### Step 2 — Topic Normalization

1. Accept `topic` argument or prompt user: `Enter research topic: `
2. Normalize to slug: `topic-slug = slugify(topic)`
3. Display: `Initializing wiki for topic: "{topic}" (slug: {topic-slug})`

### Step 3 — Prefill

Run `gowiki prefill "{topic}"` internally (not as subprocess — call the prefill module directly for efficiency).

This generates:
- 1 Summary page
- 4–8 topic pages
- 8–16 concept pages
- 3–6 foundation pages
- Initial edges

On prefill failure: log error and abort init with clear message. Do not proceed to discovery with a broken wiki scaffold.

**Output during step**:
```
[1/4] Prefill — generating wiki scaffold...
  ✓ Summary page created
  ✓ 6 topic pages created
  ✓ 12 concept pages created
  ✓ 4 foundation pages created
  ✓ 38 edges written
```

### Step 4 — Discovery (Optional)

If `--no-discover` is not set:

Run `gowiki discover --query "{topic}" --limit {discover-limit}` internally.

The discovery step fetches arXiv papers, deduplicates against wiki, ranks by relevance, and writes a shortlist JSON.

If discovery returns zero relevant papers (all skipped or score < 0.5): log warning, skip ingest step automatically, continue to index rebuild.

**Output during step**:
```
[2/4] Discover — searching arXiv for "{topic}"...
  Fetched 10 candidates
  Already ingested: 0
  Ranked 10 candidates
  Shortlist: 7 papers (score ≥ 0.5)
  Written to: raw/discovered/arxiv-{timestamp}.json
```

If `--no-discover`: print `[2/4] Discover — skipped (--no-discover)` and continue.

### Step 5 — Ingest

If `--no-ingest` is not set and discovery produced a shortlist:

Run `gowiki ingest {shortlist_json_path}` internally, processing shortlist papers sequentially.

Each paper is ingested via the standard ingest workflow: fetch arXiv metadata, LLM extraction, page write, edge write.

**Output during step**:
```
[3/4] Ingest — processing 7 papers...
  [1/7] arxiv-2301-12345 → wiki/papers/arxiv-2301-12345.md ✓
  [2/7] arxiv-2302-00001 → wiki/papers/arxiv-2302-00001.md ✓
  ...
  [7/7] arxiv-2211-00001 → wiki/papers/arxiv-2211-00001.md ✓
  Ingested: 7  Skipped: 0  Failed: 0
```

If `--no-ingest`: print `[3/4] Ingest — skipped (--no-ingest)` and continue.

### Step 6 — Index Rebuild and Graph

Run `gowiki rebuild-index` as a subprocess to update `wiki/index.md`:

```python
import subprocess
result = subprocess.run(["gowiki", "rebuild-index"], capture_output=True, text=True)
if result.returncode != 0:
    print(f"Warning: rebuild-index failed: {result.stderr}")
```

This ensures `wiki/index.md` reflects all pages created during init.

**Output during step**:
```
[4/4] Index — rebuilding wiki/index.md...
  ✓ Index updated (N total pages)
```

### Step 7 — Validation

Run `gowiki check --json` and parse results. Summarize any issues found:

```
Validation:
  🔴 0 critical errors
  🟡 2 warnings (xref-asymmetry — run `gowiki check --fix`)
  🔵 3 orphan pages (no incoming links yet — normal for new wiki)
```

If critical errors found: print `Warning: critical errors detected. Run 'gowiki check' to review.`

### Step 8 — Summary

Print final summary:

```
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
gowiki init complete — "{topic}"
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
Wiki scaffold:
  Summary pages:    1
  Topic pages:      6
  Concept pages:   12
  Foundation pages: 4

Papers ingested:    7
Total pages:       30
Edges:             85

Next steps:
  gowiki ask "your research question"
  gowiki discover --query "{topic} recent advances" --limit 20
  gowiki check --fix   # fix 2 xref warnings
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
```

Append init event to `wiki/log.md`:

```markdown
## Init — 2024-01-15T14:30:22

**Topic**: mechanistic interpretability
**Pages created**: 30
**Papers ingested**: 7
**Edges written**: 85
```

## Error Handling

| Error | Behavior |
|-------|----------|
| check-env fails (missing var) | Abort immediately with: "Run `gowiki setup` first" |
| bootstrap fails | Abort with error message |
| Prefill LLM failure | Abort init — cannot proceed without scaffold |
| Discovery network failure | Warn, skip discover + ingest, continue to index rebuild |
| Ingest partial failure | Continue remaining papers, report count in summary |
| rebuild-index failure | Warn, do not abort — pages already written |
| check failure | Report issues in summary, do not abort |

## Acceptance Criteria

| Criterion | Expected Outcome |
|-----------|-----------------|
| Empty wiki → after init → minimum content | ≥1 paper page + ≥1 topic page + `wiki/index.md` updated |
| `wiki/Summary/{topic-slug}.md` exists | Summary page created |
| `wiki/graph/edges.jsonl` non-empty | At least edges from prefill present |
| `--no-discover` skips arXiv | No `raw/discovered/` file written; no papers ingested |
| `--no-ingest` skips paper pages | `wiki/papers/` empty (only prefill pages) |
| `wiki/log.md` updated | Init event appended with topic and counts |
| `gowiki check` exits 0 or 1 | No critical errors (exit ≤ 1) after init |
| Re-running init on non-empty wiki | Prompts user before overwriting; safe if user confirms |

## LLM Agent Instructions

When running `gowiki init` on behalf of a user:

1. Confirm the topic string before running — init is a long-running multi-step operation
2. After init completes, show the summary and ask: "What would you like to explore first?"
3. Suggest running `gowiki ask` to test the wiki or `gowiki discover` for more papers
4. If the user wants to add a second topic to the same wiki, use `gowiki prefill` (not `gowiki init`)
5. If init fails at discovery (network issue), offer to run `gowiki init --no-discover` as a fallback
6. Report step-by-step progress during execution so the user knows the system is working (init can take 2–5 minutes for full LLM pipeline)

---
description: check — validate wiki structural integrity and frontmatter compliance
---

# Check Skill

Covers: `gowiki check [--fix] [--json]`

## Purpose

`gowiki check` is a structural linter for the wiki. It validates frontmatter fields, wikilink targets, graph edge consistency, and entity type constraints. It is a thin wrapper around `tools/lint.py` that provides a unified CLI entry point with optional auto-repair.

Run `gowiki check` after any ingest, edit, or prefill operation to catch integrity errors before they propagate.

## Inputs / Outputs

**Inputs**:
- All files under `wiki/` (`*.md`)
- `wiki/graph/edges.jsonl`
- `runtime/schema/entities.yaml` — entity type definitions and field rules
- `runtime/schema/edges.yaml` — valid edge type definitions and endpoint constraints

**Outputs**:
- Console: categorized issue report (pretty table or JSON)
- `--fix`: modifies `wiki/` files in-place to repair auto-fixable issues
- Exit codes:
  - `0` — no issues found
  - `1` — warnings only (🟡/🔵)
  - `2` — critical errors found (🔴)

## Check Categories

### 🔴 `missing-field` — Required frontmatter field absent

**Severity**: Critical

A required field defined in `entities.yaml` for the page's `entity_type` is absent from the YAML frontmatter.

**Detection**:
```python
for field in schema[entity_type]["required"]:
    if field not in frontmatter:
        yield Issue("missing-field", page, field=field)
```

**Required fields by entity type**:

| entity_type | Required fields |
|-------------|-----------------|
| `paper` | `title`, `entity_type`, `slug`, `authors`, `year`, `tldr`, `importance` |
| `concept` | `title`, `entity_type`, `slug`, `tldr` |
| `topic` | `title`, `entity_type`, `slug` |
| `method` | `title`, `entity_type`, `slug` |
| `person` | `title`, `entity_type`, `slug` |
| `foundation` | `title`, `entity_type`, `slug`, `foundation_type` |
| `summary` | `title`, `entity_type`, `domain` |
| `idea` | `title`, `entity_type`, `slug` |

**Auto-fix**: Insert field with default value (empty string, `[]`, or `null` per schema). Mark inserted fields with `# FIXME: auto-filled` comment.

---

### 🟡 `broken-link` — `[[slug]]` target not found

**Severity**: Warning

A wikilink reference `[[slug]]` in a page body or frontmatter string field points to a slug that has no corresponding `wiki/{type}/{slug}.md` file.

**Detection**:
```python
import re
for match in re.finditer(r'\[\[([^\]]+)\]\]', page_content):
    slug = match.group(1)
    if not wiki_slug_exists(slug):
        yield Issue("broken-link", page, target=slug)
```

**Auto-fix**: Not auto-fixable. Reported for manual review.

**Note**: `gowiki check --fix` logs broken links but does not alter them. Use `gowiki edit` to repair.

---

### 🔵 `orphan` — Page with no incoming links

**Severity**: Informational

A wiki page has zero incoming wikilinks from other pages AND zero incoming graph edges in `edges.jsonl`. Orphans are not errors but indicate pages that may be isolated from the knowledge graph.

**Detection**:
```python
all_targets = collect_all_link_targets(wiki_dir)  # [[slug]] refs + edge "to" slugs
for page in all_pages:
    if page.slug not in all_targets:
        yield Issue("orphan", page)
```

**Auto-fix**: Not auto-fixable. Informational only.

---

### 🟡 `xref-asymmetry` — Forward link without reverse

**Severity**: Warning

An edge `{from: A, to: B, type: T}` exists in `edges.jsonl` but the corresponding reverse edge `{from: B, to: A, type: reverse(T)}` is absent.

**Detection**:
```python
for edge in edges:
    reverse = make_reverse(edge)
    if reverse not in edges_set:
        yield Issue("xref-asymmetry", edge=edge, missing_reverse=reverse)
```

**Reverse type mapping**: same as in ingest skill (`builds_on` → `is_built_upon_by`, etc.)

**Auto-fix** (`--fix`): Append missing reverse edges to `wiki/graph/edges.jsonl`.

---

### 🔴 `invalid-value` — Enum or range violation

**Severity**: Critical

A frontmatter field contains a value outside its defined enum or numeric range per `entities.yaml`.

**Examples**:
- `importance: 7` (valid range: 1–5)
- `entity_type: article` (valid values: `paper`, `concept`, `topic`, `method`, `person`, `foundation`, `summary`, `idea`)
- `foundation_type: website` (valid values: `paper`, `book`, `survey`)

**Detection**:
```python
for field, rules in schema[entity_type]["fields"].items():
    value = frontmatter.get(field)
    if rules.get("enum") and value not in rules["enum"]:
        yield Issue("invalid-value", page, field=field, value=value, allowed=rules["enum"])
    if rules.get("range") and not (rules["range"][0] <= value <= rules["range"][1]):
        yield Issue("invalid-value", page, field=field, value=value, range=rules["range"])
```

**Auto-fix**: Not auto-fixable. Requires manual correction or `gowiki edit`.

---

### 🟡 `dangling-edge` — Graph edge references nonexistent page

**Severity**: Warning

An edge in `wiki/graph/edges.jsonl` has a `from` or `to` slug that does not correspond to any page in `wiki/`.

**Detection**:
```python
all_slugs = collect_all_slugs(wiki_dir)
for edge in edges:
    if edge["from"] not in all_slugs:
        yield Issue("dangling-edge", edge=edge, bad_slug=edge["from"], direction="from")
    if edge["to"] not in all_slugs:
        yield Issue("dangling-edge", edge=edge, bad_slug=edge["to"], direction="to")
```

**Auto-fix** (`--fix`): Remove dangling edges from `edges.jsonl`.

---

### 🟡 `invalid-edge-endpoint` — Edge connects wrong entity types

**Severity**: Warning

An edge type has constraints on which entity types can appear at `from` and `to` endpoints, as defined in `runtime/schema/edges.yaml`. An edge violates these constraints.

**Example** (from `edges.yaml`):
```yaml
introduces_concept:
  from: [paper, foundation]
  to: [concept, method]
```

If an edge `{from: "concept-foo", to: "topic-bar", type: "introduces_concept"}` is found, that violates the schema.

**Detection**:
```python
for edge in edges:
    from_type = get_entity_type(edge["from"])
    to_type = get_entity_type(edge["to"])
    allowed = edge_schema[edge["type"]]
    if from_type not in allowed["from"] or to_type not in allowed["to"]:
        yield Issue("invalid-edge-endpoint", edge=edge)
```

**Auto-fix**: Not auto-fixable. Requires manual review.

---

## Output Format

### Pretty Output (default)

```
gowiki check — wiki integrity report
──────────────────────────────────────
🔴 missing-field    3 issues
🟡 broken-link      5 issues
🔵 orphan           2 issues
🟡 xref-asymmetry   1 issue
🔴 invalid-value    0 issues
🟡 dangling-edge    0 issues
🟡 invalid-edge-endpoint  0 issues

Details:
  🔴 wiki/papers/arxiv-2301-12345.md — missing-field: "importance"
  🔴 wiki/papers/arxiv-2302-00001.md — missing-field: "authors"
  🟡 wiki/concepts/attention.md — broken-link: [[scaled-dot-product]] not found
  ...

Exit code: 2 (critical errors present)
Run `gowiki check --fix` to auto-repair xref-asymmetry and missing-field defaults.
```

### JSON Output (`--json`)

```json
{
  "summary": {
    "missing-field": 3,
    "broken-link": 5,
    "orphan": 2,
    "xref-asymmetry": 1,
    "invalid-value": 0,
    "dangling-edge": 0,
    "invalid-edge-endpoint": 0
  },
  "issues": [
    {
      "category": "missing-field",
      "severity": "critical",
      "page": "wiki/papers/arxiv-2301-12345.md",
      "field": "importance"
    }
  ],
  "exit_code": 2,
  "auto_fixable": ["xref-asymmetry", "dangling-edge", "missing-field"]
}
```

## `--fix` Behavior

`gowiki check --fix` auto-repairs the following categories:
- `xref-asymmetry` — appends missing reverse edges to `edges.jsonl`
- `missing-field` (defaults only) — inserts field with default value and `# FIXME: auto-filled` marker
- `dangling-edge` — removes edges with nonexistent endpoints from `edges.jsonl`

**Not auto-fixed** (require manual intervention):
- `broken-link` — target must be created or link corrected by user
- `orphan` — informational, no repair needed
- `invalid-value` — value must be corrected by user or `gowiki edit`
- `invalid-edge-endpoint` — edge semantics must be corrected manually

**Backup**: Before any `--fix` write, creates `.bak` copies:
- `wiki/graph/edges.jsonl.bak`
- `wiki/papers/{slug}.md.bak` (for each modified file)

## Implementation Notes

`gowiki check` calls `tools/lint.py` as a subprocess:

```python
import subprocess
result = subprocess.run(
    ["python", "tools/lint.py", "--wiki-dir", "wiki/", "--schema-dir", "runtime/schema/",
     "--json" if json_mode else "", "--fix" if fix_mode else ""],
    capture_output=True, text=True
)
```

The exit code from `lint.py` is passed through directly.

## Acceptance Criteria

| Criterion | Expected Outcome |
|-----------|-----------------|
| Clean wiki → exit 0 | No issues reported, exit code 0 |
| Missing required field → 🔴 critical | Issue listed, exit code 2 |
| `[[nonexistent-slug]]` → 🟡 warning | Broken link reported, exit code 1 |
| Missing reverse edge → `--fix` repairs it | Reverse edge appended to `edges.jsonl` |
| `importance: 7` → 🔴 invalid-value | Issue reported with allowed range |
| Dangling edge → `--fix` removes it | Edge removed from `edges.jsonl` |
| `--json` flag | Valid JSON output, all fields present |
| `.bak` files created before fix | Backup files present in same directory |

## LLM Agent Instructions

When running `gowiki check` on behalf of a user:

1. Always run `gowiki check` after `gowiki ingest`, `gowiki edit`, or `gowiki prefill`
2. If exit code is 2 (critical errors), do not proceed with further wiki operations until errors are resolved
3. Offer to run `gowiki check --fix` if auto-fixable issues are present
4. For `broken-link` issues, identify the missing target and offer to create it via `gowiki edit`
5. For `invalid-value` issues, show the allowed values and suggest the correct value

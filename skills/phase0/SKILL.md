---
description: Phase 0 — environment setup, bootstrap, and smoke checks
---

# Phase 0 — Setup & Bootstrap

Covers: `gowiki setup`, `gowiki doctor`, `gowiki bootstrap`, `gowiki check-env`

## Purpose

Phase 0 verifies that the environment is correctly configured before any wiki operations run. It must be completed before Phase 1 commands will work.

Phase 0 commands are intentionally side-effect-free with respect to wiki content. They touch only configuration files, directory scaffolding, and connectivity — never `wiki/` page content.

## Commands

### `gowiki setup`

Interactive first-time configuration wizard.

**Reads**: `.env` (if present), `.env.example`
**Writes**: `.env`

**Workflow**:
1. Check if `.env` exists. If not, copy from `.env.example`.
2. For each required key (`LLM_BASE_URL`, `LLM_API_KEY`, `LLM_MODEL`):
   - If already set: show masked value (first 4 chars + `****`), ask to keep or update
   - If unset: prompt interactively and write to `.env`
3. Suggest optional keys (`ARXIV_CATEGORIES`, `SEMANTIC_SCHOLAR_API_KEY`) — skip if user presses Enter
4. Print configuration summary table upon completion

**Invariants**:
- Never overwrites a non-empty value without explicit user confirmation (`y/N` prompt)
- Never writes to `~/.env` or any global/system path
- Only touches `.env` in the current project root (directory containing `pyproject.toml` or `gowiki.toml`)
- If the user aborts mid-wizard (Ctrl-C), partial writes are rolled back (`.env` restored to pre-run state)

**Error conditions**:
- `.env.example` missing → abort with message: `".env.example" not found. Is this a gowiki project root?`
- Disk write failure → abort and print error, do not leave partial `.env`

---

### `gowiki doctor`

Full environment health check with LLM connectivity test.

**Reads**: `.env`, `runtime/schema/*.yaml`, `runtime/templates/*.tmpl`
**Writes**: nothing

**Checks** (in order):

| # | Check | Severity |
|---|-------|----------|
| 1 | `LLM_BASE_URL` is set | critical |
| 2 | `LLM_API_KEY` is set | critical |
| 3 | `LLM_MODEL` is set | critical |
| 4 | `runtime/schema/entities.yaml` loadable and valid | critical |
| 5 | `runtime/schema/edges.yaml` loadable and valid | critical |
| 6 | `wiki/` directory structure present | warning |
| 7 | LLM reachable (test call: "Reply with: OK") | critical |
| 8 | `arxiv` Python package importable | warning |
| 9 | `openai` Python package importable | critical |

**Output**: Rich table with `✓`/`✗` for each check, severity indicator, and failure reason inline.

**Exit codes**:
- `0` — all checks pass
- `1` — one or more critical checks fail
- `2` — only warnings (no critical failures)

**LLM test call behavior**:
- Send a single message: `"Reply with: OK"` using configured `LLM_BASE_URL` + `LLM_API_KEY` + `LLM_MODEL`
- Timeout: 10 seconds
- Accept any response containing `"OK"` (case-insensitive) as passing
- On failure: show HTTP status code or timeout message

---

### `gowiki bootstrap`

Creates the full wiki and raw directory structure. Safe to run on existing projects.

**Reads**: nothing
**Writes**: `wiki/` subdirs, `raw/` subdirs, `wiki/index.md` (if absent), `wiki/log.md` (if absent)

**Wiki directories created**:
```
wiki/
  papers/
  concepts/
  topics/
  methods/
  people/
  foundations/
  Summary/
  graph/
  ideas/
```

**Raw directories created**:
```
raw/
  papers/
  notes/
  web/
  discovered/
  tmp/
```

**Initial files** (created only if absent):
- `wiki/index.md` — empty index with frontmatter stub
- `wiki/log.md` — empty log with frontmatter stub

**Idempotent**: safe to re-run on any existing project. Existing files and directories are never modified.

**Output**: list of created paths (skipped if already present).

---

### `gowiki check-env`

Quick environment status (no LLM call, no network I/O).

**Reads**: `.env`
**Writes**: nothing

**Output**: table with columns:

| Variable | Value (masked) | Status |
|----------|---------------|--------|
| `LLM_BASE_URL` | `https://api.op****` | ✓ set |
| `LLM_API_KEY` | `sk-****` | ✓ set |
| `LLM_MODEL` | `gpt-4o` | ✓ set |
| `ARXIV_CATEGORIES` | _(not set)_ | – optional |
| `SEMANTIC_SCHOLAR_API_KEY` | _(not set)_ | – optional |

Also prints:
- Python version
- Virtual environment path and activation status
- `gowiki` package version

**Exit codes**: always `0` (informational only).

---

## Invariants (All Phase 0 Commands)

1. **No wiki content side effects**: Phase 0 commands never create, modify, or delete files under `wiki/papers/`, `wiki/concepts/`, `wiki/topics/`, etc.
2. **No LLM calls except doctor**: Only `gowiki doctor` makes an LLM call, and only as a connectivity test.
3. **No arXiv queries**: Phase 0 never queries the arXiv API.
4. **Idempotent bootstrap**: Re-running `gowiki bootstrap` is always safe.
5. **Masked secrets**: All output involving API keys shows at most 4 unmasked characters.

## Acceptance Criteria

| Criterion | Command | Expected Outcome |
|-----------|---------|-----------------|
| Fresh directory → all subdirs created | `gowiki bootstrap` | All 9 wiki dirs + 5 raw dirs present |
| Configured environment → health pass | `gowiki doctor` | Exit code 0, all checks ✓ |
| Empty `.env` → usable config written | `gowiki setup` | `.env` contains all three required keys |
| Phase 0 never touches wiki content | any Phase 0 cmd | No files modified under `wiki/{papers,concepts,...}/` |
| Partial `.env` → setup completes it | `gowiki setup` | Missing keys prompted; existing keys preserved |
| Missing `LLM_API_KEY` → doctor flags it | `gowiki doctor` | Exit code 1, check #2 shows ✗ critical |
| check-env runs without network | `gowiki check-env` | Completes in <1s, no HTTP calls |

## LLM Agent Instructions

When executing Phase 0 commands on behalf of a user:

- Always run `gowiki check-env` before `gowiki doctor` to surface any obviously missing vars first
- If `gowiki doctor` exits 1, identify which critical check failed and suggest the corrective action
- Do not retry `gowiki doctor` in a loop — report failures immediately
- If `gowiki bootstrap` is needed, run it before any Phase 1 commands
- Never read or transmit the full value of `LLM_API_KEY` — always use masked representations in output

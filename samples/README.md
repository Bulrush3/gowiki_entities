# gowiki Sample Project

A minimal end-to-end demo of gowiki Phase 0 → Phase 1 workflow.

## Demo flow

```bash
cd samples/
gowiki bootstrap
gowiki doctor

# Phase 1: Build a RAG knowledge base
gowiki prefill NLP
gowiki discover --query "retrieval augmented generation" --limit 10
gowiki ingest raw/discovered/arxiv-*.json
gowiki check
gowiki ask "What are the main retrieval approaches in RAG?"
```

## Sample files included

- `raw/papers/` — 2 sample arXiv IDs to ingest
- `sample-discover-output.json` — example discover output for offline testing
- `expected-wiki/` — expected wiki structure after demo run

## Offline ingest test

```bash
gowiki ingest 2005.11401 2310.11511
```

These arXiv IDs are:
- `2005.11401` — "Retrieval-Augmented Generation for Knowledge-Intensive NLP Tasks"
- `2310.11511` — "Self-RAG: Learning to Retrieve, Generate, and Critique through Self-Reflection"

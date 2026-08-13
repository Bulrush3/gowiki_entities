"""Phase 1 command implementations for gowiki.

Commands
--------
ingest_cmd   -- ingest papers (arXiv IDs, JSON discover output, PDFs, Markdown)
discover_cmd -- search arXiv for candidate papers, rank & shortlist
ask_cmd      -- answer a question grounded in the wiki
check_cmd    -- lint the wiki (wraps tools/lint.py)
prefill_cmd  -- seed wiki/foundations/ from the domain catalog
edit_cmd     -- LLM-driven wiki edit via plan/apply
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml
from rich.console import Console
from rich.panel import Panel
from rich.table import Table
import typer

from gowiki.llm import adapter as llm_adapter
from gowiki.agent import prompt_assembler, safe_write
from gowiki.agent.plan_apply import EditPlan, apply as plan_apply_apply, preview as plan_preview
from gowiki.agent import skill_loader
from gowiki.tools import textutil

console = Console()

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

# Absolute path to tools/ — works regardless of cwd or project_root
_TOOLS_DIR = Path(__file__).resolve().parent.parent / "tools"


def _tool_script(name: str) -> str:
    """Return absolute path to a tool script (e.g. 'research_wiki.py')."""
    absolute = _TOOLS_DIR / name
    if absolute.exists():
        return str(absolute)
    # fallback kept for repo-checkout runs
    return f"src/gowiki/tools/{name}"


def _python_bin(project_root: Path) -> str:
    """Resolve the venv Python interpreter, falling back to system python3."""
    for candidate in [
        project_root / ".venv" / "bin" / "python",
        project_root / ".venv" / "Scripts" / "python.exe",
        Path(".venv") / "bin" / "python",
        Path(".venv") / "Scripts" / "python.exe",
    ]:
        if candidate.is_file():
            return str(candidate)
    return sys.executable or "python3"


def _run_tool(args: list[str], *, capture: bool = True, check: bool = False, cwd: Path | None = None) -> subprocess.CompletedProcess:
    """Run a subprocess, streaming output when capture=False."""
    return subprocess.run(
        args,
        capture_output=capture,
        text=True,
        check=check,
        cwd=cwd,
    )


def _slug(title: str, project_root: Path) -> str:
    """Generate a wiki slug for *title* via research_wiki.py."""
    py = _python_bin(project_root)
    res = _run_tool(
        [py, "src/gowiki/tools/research_wiki.py", "slug", title],
        cwd=project_root,
    )
    slug = res.stdout.strip()
    if not slug:
        # Fallback: тот же слагификатор, что и в research_wiki.py
        slug = textutil.slugify(title)
    return slug


def _wiki_root(project_root: Path) -> Path:
    return project_root / "wiki"


def _existing_paper_slugs(project_root: Path) -> set[str]:
    """Return the set of slug stems already present in wiki/papers/."""
    papers_dir = _wiki_root(project_root) / "papers"
    if not papers_dir.exists():
        return set()
    return {p.stem for p in papers_dir.glob("*.md")}


def _rebuild_index(project_root: Path) -> None:
    py = _python_bin(project_root)
    res = _run_tool(
        [py, "src/gowiki/tools/research_wiki.py", "rebuild-index",
         str(_wiki_root(project_root))],
        cwd=project_root,
    )
    if res.returncode != 0:
        console.print(f"[yellow]rebuild-index warning:[/yellow] {res.stderr.strip()}")


def _log(project_root: Path, message: str) -> None:
    py = _python_bin(project_root)
    _run_tool(
        [py, "src/gowiki/tools/research_wiki.py", "log",
         str(_wiki_root(project_root)), message],
        cwd=project_root,
    )


# Valid edge types from runtime/schema/edges.yaml
_VALID_EDGE_TYPES = {
    "addresses_gap", "builds_on", "challenges", "contradicts",
    "critiques_concept", "derived_from", "extends", "extends_concept",
    "inspired_by", "introduces_concept", "invalidates", "same_problem_as",
    "similar_method_to", "supersedes", "supports", "tested_by", "uses_concept", "uses_method",
}

# Edge types that require papers/* → concepts/* endpoint
_CONCEPT_EDGES = {"uses_concept", "introduces_concept", "extends_concept", "critiques_concept", "uses_concept"}

# Fallback map for LLM hallucinated edge types
_EDGE_TYPE_FALLBACK: dict[str, str] = {
    "related_to": "builds_on",
    "references": "builds_on",
    "cites": "builds_on",
    "based_on": "builds_on",
    "improves_on": "extends",
    "improves": "extends",
    "uses": "uses_concept",
    "applies": "uses_concept",
    "similar_to": "same_problem_as",
    "competes_with": "same_problem_as",
    "is_used_by": "uses_concept",
    "uses_method": "uses_method",
    "is_introduced_by": None,
}

def _weight_to_confidence(val) -> str:
    """Normalise weight (float) or confidence (str) to 'high'|'medium'|'low'."""
    if val is None:
        return "medium"
    if isinstance(val, str):
        if val in ("high", "medium", "low"):
            return val
        try:
            val = float(val)
        except ValueError:
            return "medium"
    # float 0.0–1.0
    if val >= 0.7:
        return "high"
    if val >= 0.4:
        return "medium"
    return "low"


def _sanitize_edge(
    from_slug: str,
    to_id: str,
    edge_type: str,
    confidence: str,
    evidence: str,
    project_root: Path,
) -> tuple[str, str, str, str, str] | None:
    """Validate and fix an LLM-proposed edge. Returns (from_id, to_id, type, confidence, evidence) or None to skip."""
    # 1. Normalise edge type
    if edge_type not in _VALID_EDGE_TYPES:
        fixed = _EDGE_TYPE_FALLBACK.get(edge_type)
        if fixed:
            console.print(f"  [dim]edge type '{edge_type}' → '{fixed}'[/dim]")
            edge_type = fixed
        else:
            console.print(f"  [yellow]skip edge: unknown type '{edge_type}'[/yellow]")
            return None
    
    # # 1b. Направление uses_concept: всегда papers/* → concepts/*
    # if edge_type == "uses_concept":
    #     from_full = f"papers/{from_slug}"
    #     to_clean_check = to_id.replace("wiki/", "").strip("/")
    #     from_is_paper = from_full.startswith("papers/")
    #     to_is_concept = (
    #         to_clean_check.startswith("concepts/")
    #         or to_clean_check.startswith("foundations/")
    #     )
    #     if not from_is_paper or not to_is_concept:
    #         # Попробовать флипнуть
    #         if (
    #             to_clean_check.startswith("papers/")
    #             and from_full.startswith("concepts/")  # никогда не бывает, но для симметрии
    #         ):
    #             console.print(f"  [dim]flip uses_concept: {from_full} ↔ {to_id}[/dim]")
    #             from_slug, to_id = to_clean_check[len("papers/"):], from_full
    #         else:
    #             console.print(
    #                 f"  [yellow]skip edge: uses_concept wrong direction "
    #                 f"papers/{from_slug} → {to_id}[/yellow]"
    #             )
    #             return None

    # 2. Ensure evidence is present (required by schema for all edges)
    if not evidence:
        evidence = f"proposed by LLM during ingest of {from_slug}"

    # 3. Ensure confidence is valid
    if confidence not in ("high", "medium", "low"):
        confidence = "medium"

    # 4. Resolve to_id: strip wiki/ prefix if present, then determine correct dir
    to_clean = to_id.replace("wiki/", "").strip("/")

    # 4a. If to_id is concepts/foo but file doesn't exist — check if foundations/ has it
    if to_clean.startswith("concepts/"):
        wiki_root = _wiki_root(project_root)
        slug_only = to_clean[len("concepts/"):]
        if not (wiki_root / "concepts" / f"{slug_only}.md").exists():
            if (wiki_root / "foundations" / f"{slug_only}.md").exists():
                to_clean = f"foundations/{slug_only}"
                if edge_type in ("uses_concept", "builds_on"):
                    edge_type = "derived_from"

    # Для concept-edges: если LLM поставил papers/ префикс — убрать и резолвить как концепт
    if edge_type in _CONCEPT_EDGES and to_clean.startswith("papers/"):
        slug_only = to_clean[len("papers/"):]
        wiki_root = _wiki_root(project_root)
        if (wiki_root / "concepts" / f"{slug_only}.md").exists():
            to_clean = f"concepts/{slug_only}"
        elif (wiki_root / "foundations" / f"{slug_only}.md").exists():
            to_clean = f"foundations/{slug_only}"
            edge_type = "derived_from"
        else:
            to_clean = f"concepts/{slug_only}"  # новый концепт
        console.print(f"  [dim]uses_concept: papers/ prefix stripped → {to_clean}[/dim]")
        
    # If to_id already has a dir prefix (concepts/foo, papers/foo) — keep it
    if "/" not in to_clean:
        # Bare slug — figure out which dir it lives in
        wiki_root = _wiki_root(project_root)
        slug_only = to_clean
        # For concept-type edges, look in concepts/ first, then foundations/
        if edge_type in _CONCEPT_EDGES:
            if (wiki_root / "concepts" / f"{slug_only}.md").exists():
                to_clean = f"concepts/{slug_only}"
            elif (wiki_root / "foundations" / f"{slug_only}.md").exists():
                # foundations are not concepts/ — remap edge to builds_on
                console.print(f"  [dim]edge {edge_type} → builds_on (target is in foundations/)[/dim]")
                edge_type = "builds_on"
                to_clean = f"foundations/{slug_only}"
            elif (wiki_root / "methods" / f"{slug_only}.md").exists():
                # target is a method — keep uses_concept, correct dir
                to_clean = f"methods/{slug_only}"
            else:
                to_clean = f"concepts/{slug_only}"
        else:
            # For paper-to-paper edges, look in papers/
            if (wiki_root / "papers" / f"{slug_only}.md").exists():
                to_clean = f"papers/{slug_only}"
            elif (wiki_root / "foundations" / f"{slug_only}.md").exists():
                to_clean = f"foundations/{slug_only}"
                edge_type = "builds_on"  # always valid for foundations
            elif (wiki_root / "concepts" / f"{slug_only}.md").exists():
                to_clean = f"concepts/{slug_only}"
            else:
                to_clean = f"papers/{slug_only}"

    from_id = f"papers/{from_slug}"
    return from_id, to_clean, edge_type, confidence, evidence


def _add_edge(
    project_root: Path,
    from_id: str,
    to_id: str,
    edge_type: str,
    confidence: str,
    evidence: str,
) -> None:
    py = _python_bin(project_root)
    res = _run_tool(
        [
            py, _tool_script("research_wiki.py"), "add-edge",
            str(_wiki_root(project_root)),
            "--from", from_id,
            "--to", to_id,
            "--type", edge_type,
            "--confidence", confidence,
            "--evidence", evidence,
        ],
        cwd=project_root,
    )
    if res.returncode != 0:
        console.print(f"[yellow]add-edge warning:[/yellow] {res.stderr.strip() or res.stdout.strip()}")


def _read_edges_jsonl(project_root: Path) -> list[dict]:
    edges_path = _wiki_root(project_root) / "graph" / "edges.jsonl"
    if not edges_path.exists():
        return []
    edges = []
    for line in edges_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            try:
                edges.append(json.loads(line))
            except json.JSONDecodeError:
                pass
    return edges


def _read_wiki_page(path: Path) -> tuple[dict, str]:
    """Return (frontmatter_dict, body_text) for a wiki page."""
    import re
    text = path.read_text(encoding="utf-8")
    fm_match = re.match(r"^---\s*\n(.*?)\n---\s*\n", text, re.DOTALL)
    if fm_match:
        try:
            fm = yaml.safe_load(fm_match.group(1)) or {}
        except yaml.YAMLError:
            fm = {}
        body = text[fm_match.end():]
    else:
        fm = {}
        body = text
    return fm, body

def _build_wikilinks_section(
    project_root: Path, slug: str
) -> str:
    """Read edges.jsonl and build ## Relations block with Obsidian wikilinks."""
    edges_path = _wiki_root(project_root) / "graph" / "edges.jsonl"
    if not edges_path.exists():
        return ""

    lines = []
    seen = set()
    for raw in edges_path.read_text(encoding="utf-8").splitlines():
        raw = raw.strip()
        if not raw:
            continue
        try:
            e = json.loads(raw)
        except json.JSONDecodeError:
            continue

        src = e.get("source", e.get("from", ""))
        tgt = e.get("target", e.get("to", ""))
        etype = e.get("type", "related_to")

        src_slug = src.split("/")[-1]
        tgt_slug = tgt.split("/")[-1]

        if src_slug == slug and tgt_slug not in seen:
            lines.append(f"- [[{tgt_slug}]] ({etype})")
            seen.add(tgt_slug)
        elif tgt_slug == slug and src_slug not in seen:
            lines.append(f"- [[{src_slug}]] ← ({etype})")
            seen.add(src_slug)

    if not lines:
        return ""
    return "\n## Relations\n\n" + "\n".join(lines) + "\n"

def _build_page_content(frontmatter: dict, body: str) -> str:
    """Render a wiki page string from frontmatter dict + body."""
    fm_str = yaml.dump(frontmatter, allow_unicode=True, default_flow_style=False).strip()
    return f"---\n{fm_str}\n---\n\n{body.lstrip()}"

# ---------------------------------------------------------------------------
# Foundation index helpers
# ---------------------------------------------------------------------------

def _build_foundations_index(project_root: Path) -> dict[str, dict]:
    """Return {slug: {title, aliases}} for all pages in wiki/foundations/."""
    index: dict[str, dict] = {}
    foundations_dir = _wiki_root(project_root) / "foundations"
    if not foundations_dir.exists():
        return index
    for f in sorted(foundations_dir.glob("*.md")):
        try:
            fm, _ = _read_wiki_page(f)
        except OSError:
            continue
        title = fm.get("title", f.stem)
        aliases = fm.get("aliases", []) or []
        if not isinstance(aliases, list):
            aliases = []
        index[f.stem] = {"title": title, "aliases": [str(a) for a in aliases]}
    return index


def _normalize_for_match(text: str) -> str:
    """Lowercase, strip punctuation, collapse whitespace. Unicode-aware."""
    return textutil.normalize_text(text)


def _jaccard_score(a: str, b: str) -> float:
    """Token-level Jaccard similarity between two strings.

    Russian words are compared by stem, so «узких» and «узкое» match.
    """
    return textutil.jaccard(a, b)


def _phrase_match_score(a: str, b: str) -> float:
    """Score 0-1 between two short phrases. Mirrors research_wiki.py logic."""
    if not a or not b:
        return 0.0
    na, nb = _normalize_for_match(a), _normalize_for_match(b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    if na in nb or nb in na:
        shorter = na if len(na) < len(nb) else nb
        if len(shorter.split()) >= 2:
            return 0.85
    j = _jaccard_score(a, b)
    if j >= 0.7:
        return j
    if j >= 0.4:
        return 0.4 + (j - 0.4) * 0.5
    return 0.0


def _find_similar_foundation(
    candidate_title: str,
    foundations_index: dict[str, dict],
    threshold: float = 0.40,
) -> tuple[str, float] | None:
    """Return (foundation_slug, score) if candidate_title matches a foundation, else None."""
    best_slug: str | None = None
    best_score: float = 0.0
    for f_slug, info in foundations_index.items():
        names = [info["title"]] + info["aliases"]
        for name in names:
            score = _phrase_match_score(candidate_title, name)
            if score > best_score:
                best_score = score
                best_slug = f_slug
    if best_slug and best_score >= threshold:
        return best_slug, best_score
    return None


def _append_key_paper_to_concept(c_path: Path, paper_slug: str, project_root: Path, dry_run: bool) -> None:
    """Append [[paper_slug]] to key_papers frontmatter of an existing concept page."""
    try:
        fm, body = _read_wiki_page(c_path)
        kp = fm.get("key_papers", []) or []
        if not isinstance(kp, list):
            kp = []
        link = f"[[{paper_slug}]]"
        if link not in kp:
            kp.append(link)
            fm["key_papers"] = kp
            if not dry_run:
                c_path.write_text(_build_page_content(fm, body), encoding="utf-8")
            console.print(f"  [update] {c_path.name} (appended {link} to key_papers)")
    except OSError as exc:
        console.print(f"  [yellow]Could not update {c_path.name}: {exc}[/yellow]")


# ---------------------------------------------------------------------------
# Semantic Scholar enrichment
# ---------------------------------------------------------------------------

def _enrich_from_semantic_scholar(arxiv_id: str) -> dict:
    """
    Fetch extra metadata from Semantic Scholar API by arXiv ID.
    Returns dict with: citation_count, influential_citation_count,
    references (list of {title, arxiv_id}), authors (list of {name, h_index, paper_count}).
    Returns empty dict on any failure (offline / no arxiv_id).
    """
    if not arxiv_id:
        return {}
    try:
        import urllib.request, json as _json, time
        # Semantic Scholar public API — no key needed for basic fields
        fields = "citationCount,influentialCitationCount,authors.name,authors.hIndex,authors.paperCount,references.title,references.externalIds"
        url = (
            f"https://api.semanticscholar.org/graph/v1/paper/arXiv:{arxiv_id}"
            f"?fields={fields}"
        )
        req = urllib.request.Request(url, headers={"User-Agent": "gowiki/1.0"})
        
        for attempt in range(3):
            try:
                with urllib.request.urlopen(req, timeout=12) as resp:
                    data = _json.loads(resp.read().decode())
                break
            except Exception as exc:
                if "403" in str(exc) or "429" in str(exc):
                    wait = 5*(attempt + 1)
                    console.print(f" [dim]S2 rate limit, wait {wait}s...[/dim]")
                    time.sleep(wait)
                    if attempt == 2:
                        raise
                else:
                    raise
        refs: list[dict] = []
        for r in (data.get("references") or [])[:50]:
            ext = r.get("externalIds") or {}
            refs.append({
                "title": r.get("title", ""),
                "arxiv_id": ext.get("ArXiv", ""),
            })

        authors: list[dict] = []
        for a in (data.get("authors") or []):
            authors.append({
                "name": a.get("name", ""),
                "h_index": a.get("hIndex", 0),
                "paper_count": a.get("paperCount", 0),
            })

        return {
            "citation_count": data.get("citationCount", 0),
            "influential_citation_count": data.get("influentialCitationCount", 0),
            "authors_enriched": authors,
            "references": refs,
        }
    except Exception as exc:
        console.print(f"  [dim]Semantic Scholar unavailable: {exc}[/dim]")
        return {}


# ---------------------------------------------------------------------------
# citations.jsonl helpers
# ---------------------------------------------------------------------------

def _write_citation(project_root: Path, from_id: str, to_id: str, source: str = "semantic_scholar") -> None:
    """Append a citation record to wiki/graph/citations.jsonl (dedup by from+to)."""
    citations_path = _wiki_root(project_root) / "graph" / "citations.jsonl"
    citations_path.parent.mkdir(parents=True, exist_ok=True)

    # Dedup check
    existing: set[tuple[str, str]] = set()
    if citations_path.exists():
        for line in citations_path.read_text(encoding="utf-8").splitlines():
            try:
                rec = json.loads(line)
                existing.add((rec.get("from", ""), rec.get("to", "")))
            except json.JSONDecodeError:
                continue

    key = (from_id, to_id)
    if key in existing:
        return

    record = {
        "from": from_id,
        "to": to_id,
        "source": source,
        "date": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
    }
    with citations_path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")


def _stitch_citation_graph(
    project_root: Path,
    paper_slug: str,
    references: list[dict],
    dry_run: bool,
) -> None:
    """
    Cross-link paper_slug against already-ingested papers via citations.jsonl.
    For each reference: if its arxiv_id or title matches an existing wiki/papers/*.md,
    write a citation record AND a builds_on edge.
    """
    if not references:
        return

    wiki_root = _wiki_root(project_root)
    papers_dir = wiki_root / "papers"
    if not papers_dir.exists():
        return

    # Build lookup: arxiv_id → slug, title_norm → slug
    arxiv_to_slug: dict[str, str] = {}
    title_to_slug: dict[str, str] = {}
    for md in papers_dir.glob("*.md"):
        try:
            fm, _ = _read_wiki_page(md)
        except OSError:
            continue
        s = md.stem
        if ax := fm.get("arxiv", fm.get("arxiv_id", "")):
            arxiv_to_slug[ax.split("v")[0]] = s
        if t := fm.get("title", ""):
            title_to_slug[_normalize_for_match(t)] = s

    for ref in references:
        ref_arxiv = (ref.get("arxiv_id") or "").split("v")[0]
        ref_title_norm = _normalize_for_match(ref.get("title") or "")

        target_slug: str | None = None
        if ref_arxiv and ref_arxiv in arxiv_to_slug:
            target_slug = arxiv_to_slug[ref_arxiv]
        elif ref_title_norm and ref_title_norm in title_to_slug:
            target_slug = title_to_slug[ref_title_norm]

        if not target_slug or target_slug == paper_slug:
            continue

        from_id = f"papers/{paper_slug}"
        to_id = f"papers/{target_slug}"
        console.print(f"  [dim]citation: {from_id} → {to_id}[/dim]")
        if not dry_run:
            _write_citation(project_root, from_id, to_id)
            # Also add builds_on edge if not already present
            _add_edge(
                project_root,
                from_id=from_id,
                to_id=to_id,
                edge_type="builds_on",
                confidence="high",
                evidence=f"cited in reference list of {paper_slug} (Semantic Scholar)",
            )


# ---------------------------------------------------------------------------
# people/ helpers
# ---------------------------------------------------------------------------

def _upsert_people_pages(
    project_root: Path,
    authors_enriched: list[dict],
    paper_slug: str,
    paper_title: str,
    dry_run: bool,
) -> None:
    """
    Create or update wiki/people/{slug}.md for each author.
    Only called when paper importance >= 4.
    """
    if not authors_enriched:
        return

    people_dir = _wiki_root(project_root) / "people"
    people_dir.mkdir(parents=True, exist_ok=True)

    for author in authors_enriched:
        name = (author.get("name") or "").strip()
        if not name:
            continue
        a_slug = textutil.slugify(name)
        a_path = people_dir / f"{a_slug}.md"

        paper_link = f"[[{paper_slug}]] — {paper_title[:60]}"

        if a_path.exists():
            # Append paper to notable_works list
            try:
                fm, body = _read_wiki_page(a_path)
                nw = fm.get("notable_works", []) or []
                if not isinstance(nw, list):
                    nw = []
                if paper_link not in nw:
                    nw.append(paper_link)
                    fm["notable_works"] = nw
                    if not dry_run:
                        a_path.write_text(_build_page_content(fm, body), encoding="utf-8")
                    console.print(f"  [update] people/{a_slug}.md")
            except OSError:
                pass
        else:
            fm = {
                "title": name,
                "slug": a_slug,
                "name": name,
                "h_index": author.get("h_index", 0),
                "paper_count": author.get("paper_count", 0),
                "notable_works": [paper_link],
            }
            body = f"## Bio\n\n(auto-created from Semantic Scholar)\n\n## Notable works\n\n- {paper_link}\n"
            rec = safe_write.write_page(
                a_path,
                _build_page_content(fm, body),
                project_root=project_root,
                dry_run=dry_run,
                overwrite=False,
            )
            console.print(f"  [{rec.action}] {rec.path}")
            if not dry_run and rec.action != "skip":
                _add_edge(
                    project_root,
                    from_id=f"papers/{paper_slug}",
                    to_id=f"people/{a_slug}",
                    edge_type="builds_on",
                    confidence="high",
                    evidence=f"author of paper {paper_slug}",
                )


# ---------------------------------------------------------------------------
# methods/ helpers
# ---------------------------------------------------------------------------

def _upsert_methods_pages(
    project_root: Path,
    methods: list[dict],
    paper_slug: str,
    dry_run: bool,
) -> None:
    """
    Create or update wiki/methods/{slug}.md for each method proposed by LLM.
    Expected method dict: {slug, title, description}.
    """
    if not methods:
        return

    methods_dir = _wiki_root(project_root) / "methods"
    methods_dir.mkdir(parents=True, exist_ok=True)

    for method in methods:
        m_slug = (method.get("slug") or "").strip()
        m_title = (method.get("title") or "").strip()
        m_desc = (method.get("description") or "").strip()
        if not m_slug or not m_title:
            continue

        m_path = methods_dir / f"{m_slug}.md"
        paper_link = f"[[{paper_slug}]]"

        if m_path.exists():
            try:
                fm, body = _read_wiki_page(m_path)
                kp = fm.get("key_papers", []) or []
                if not isinstance(kp, list):
                    kp = []
                if paper_link not in kp:
                    kp.append(paper_link)
                    fm["key_papers"] = kp
                    if not dry_run:
                        m_path.write_text(_build_page_content(fm, body), encoding="utf-8")
                    console.print(f"  [update] methods/{m_slug}.md")
            except OSError:
                pass
        else:
            m_fm = {
                "title": m_title,
                "name": m_title,
                "slug": m_slug,
                "type": "other",
                "tags":[],
                "key_papers": [paper_link],
            }
            m_body = f"## Description\n\n{m_desc}\n\n## Key papers\n\n- {paper_link}\n"
            rec = safe_write.write_page(
                m_path,
                _build_page_content(m_fm, m_body),
                project_root=project_root,
                dry_run=dry_run,
                overwrite=False,
            )
            console.print(f"  [{rec.action}] {rec.path}")
            if not dry_run and rec.action != "skip":
                _add_edge(
                    project_root,
                    from_id=f"papers/{paper_slug}",
                    to_id=f"methods/{m_slug}",
                    edge_type="uses_method",
                    confidence="high",
                    evidence=f"method proposed by LLM during ingest of {paper_slug}",
                )


# ---------------------------------------------------------------------------
# topics/ update helper
# ---------------------------------------------------------------------------

def _update_topics_pages(
    project_root: Path,
    paper_slug: str,
    paper_title: str,
    paper_tags: list[str],
    dry_run: bool,
) -> None:
    """
    Add paper link to any wiki/topics/*.md whose title or slug matches a paper tag.
    Only updates existing topic pages (created by `gowiki init`); does not create new ones.
    """
    topics_dir = _wiki_root(project_root) / "topics"
    if not topics_dir.exists():
        return

    paper_link = f"- [[{paper_slug}]] — {paper_title[:70]}"
    tags_norm = {_normalize_for_match(t) for t in paper_tags if t}

    for topic_md in sorted(topics_dir.glob("*.md")):
        try:
            fm, body = _read_wiki_page(topic_md)
        except OSError:
            continue

        topic_title_norm = _normalize_for_match(fm.get("title", topic_md.stem))
        topic_slug_norm = _normalize_for_match(topic_md.stem)

        # Match if any paper tag is similar to the topic title
        matched = (
            topic_slug_norm in tags_norm
            or topic_title_norm in tags_norm
            or any(
                _phrase_match_score(tag_raw, fm.get("title", topic_md.stem)) >= 0.50
                for tag_raw in paper_tags
            )
        )
        if not matched:
            continue

        # Avoid duplicate entries
        if f"[[{paper_slug}]]" in body:
            continue

        # Append under a ## Papers section, or at end of file
        if "## Papers" in body:
            body = body.replace("## Papers", f"## Papers", 1)
            # Insert after the section header
            lines = body.splitlines(keepends=True)
            insert_at = next(
                (i + 1 for i, l in enumerate(lines) if l.strip() == "## Papers"),
                len(lines),
            )
            lines.insert(insert_at, paper_link + "\n")
            body = "".join(lines)
        else:
            body = body.rstrip() + f"\n\n## Papers\n\n{paper_link}\n"

        console.print(f"  [update] topics/{topic_md.name} (+{paper_slug})")
        if not dry_run:
            topic_md.write_text(_build_page_content(fm, body), encoding="utf-8")

# ---------------------------------------------------------------------------
# ingest_cmd
# ---------------------------------------------------------------------------

def ingest_cmd(
    sources: list[str],
    project_root: Path,
    dry_run: bool = False,
) -> None:
    """Ingest papers into the wiki.

    Sources may be arXiv IDs, JSON discover-output files, PDF files, or
    Markdown/text files.
    """
    safe_write.clear_audit()
    py = _python_bin(project_root)

    # Collect paper dicts from all sources
    paper_dicts: list[dict[str, Any]] = []

    for source in sources:
        source_path = Path(source)

        # ---- arXiv ID --------------------------------------------------------
        if _looks_like_arxiv_id(source):
            console.print(f"[cyan]Fetching arXiv metadata for[/cyan] {source}")
            papers = _fetch_arxiv_metadata([source])
            paper_dicts.extend(papers)

        # ---- JSON discover output --------------------------------------------
        elif source_path.suffix.lower() == ".json" and source_path.exists():
            console.print(f"[cyan]Loading discover JSON[/cyan] {source_path}")
            try:
                data = json.loads(source_path.read_text(encoding="utf-8"))
                items = data if isinstance(data, list) else [data]
                raw_papers_dir = project_root / "raw" / "papers"
                for item in items:
                    aid = item.get("arxiv_id", item.get("arxiv", "")) or ""
                    # Ищем PDF: raw/papers/<arxiv_id>.pdf
                    pdf_path = raw_papers_dir / f"{aid}.pdf" if aid else None
                    if pdf_path and pdf_path.exists():
                        console.print(f"  [dim]PDF found for {aid}, extracting text...[/dim]")
                        pdf_text = _extract_pdf_text(pdf_path)
                        item = {**item, "_full_text": pdf_text[:20000]}
                    else:
                        if aid:
                            console.print(f"  [dim]No PDF for {aid} — LLM will use abstract only[/dim]")
                    paper_dicts.append(item)
            except (json.JSONDecodeError, OSError) as exc:
                console.print(f"[red]Failed to load JSON {source_path}: {exc}[/red]")

        # ---- PDF file --------------------------------------------------------
        elif source_path.suffix.lower() == ".pdf" and source_path.exists():
            console.print(f"[cyan]Extracting text from PDF[/cyan] {source_path}")
            text = _extract_pdf_text(source_path)
            meta = _parse_pdf_metadata(text, source_path)
            console.print(f"  title: [bold]{meta['title'][:80]}[/bold]")
            console.print(f"  abstract: {len(meta['abstract'])} chars")
            paper_dicts.append({
                **meta,
                "arxiv_url": "",
                "category": "",
                "_source_path": str(source_path),
            })

        # ---- Markdown / text file -------------------------------------------
        elif source_path.suffix.lower() in {".md", ".txt", ".tex"} and source_path.exists():
            console.print(f"[cyan]Reading document[/cyan] {source_path}")
            text = source_path.read_text(encoding="utf-8", errors="replace")
            fm, body = _read_wiki_page(source_path) if source_path.suffix == ".md" else ({}, text)
            paper_dicts.append({
                "title": fm.get("title", source_path.stem.replace("-", " ")),
                "abstract": body[:20000],
                "authors": fm.get("authors", []),
                "arxiv_id": fm.get("arxiv", fm.get("arxiv_id", "")),
                "arxiv_url": "",
                "year": fm.get("year", datetime.now(timezone.utc).year),
                "category": "",
            })

        else:
            console.print(f"[yellow]Unknown source type or file not found:[/yellow] {source}")

    if not paper_dicts:
        console.print("[yellow]No papers to ingest.[/yellow]")
        return

    existing_slugs = _existing_paper_slugs(project_root)
    ingested: list[str] = []

    # Build foundations index once (slug → {title, aliases}) for cross-linking
    foundations_index = _build_foundations_index(project_root)

    for paper in paper_dicts:
        title = paper.get("title", "").strip()
        if not title:
            console.print("[yellow]Skipping paper with no title.[/yellow]")
            continue

        slug = _slug(title, project_root)

        # Dedup check
        if slug in existing_slugs:
            console.print(f"[dim]Skip (already ingested):[/dim] {slug}")
            continue

        console.print(f"[green]Ingesting:[/green] {title[:60]} → {slug}")

        # Semantic Scholar enrichment (non-blocking — fails silently)
        arxiv_id = paper.get("arxiv_id", paper.get("arxiv", "")) or ""
        ss_data = _enrich_from_semantic_scholar(arxiv_id)
        if ss_data:
            paper = {**paper, **ss_data}  # merge enrichment into paper dict
            console.print(
                f"  [dim]S2: {ss_data.get('citation_count', 0)} citations, "
                f"{len(ss_data.get('references', []))} refs, "
                f"{len(ss_data.get('authors_enriched', []))} authors[/dim]"
            )
        
        # Build LLM messages with 'ingest' skill
        full_text = paper.pop("_full_text", "") or ""
        paper_context = json.dumps(paper, ensure_ascii=False, indent=2)

        user_msg = (
            f"Ingest the following paper into the wiki. "
            f"Generate a COMPLETE wiki page with detailed Summary (3-5 paragraphs), "
            f"Contributions (3-5 items), Limitations (2-3 items), and Related work notes.\n\n"
            f"Paper metadata:\n{paper_context}"
        )
        if full_text:
            user_msg += (
                f"\n\nFull paper text (use this to write a thorough Summary):\n{full_text}"
            )

        # foundations info for LLM — title + aliases so it can pick the right slug
        foundations_lines = [
            f"  foundations/{s} — {info['title']}"
            + (f" (aliases: {', '.join(info['aliases'])})" if info["aliases"] else "")
            for s, info in sorted(foundations_index.items())
        ]
        extra_ctx = (
            f"Existing paper slugs (for paper→paper edges): {sorted(existing_slugs)}\n\n"
            f"Foundation concepts (use 'derived_from' edge type, do NOT create duplicate concepts):\n"
            + ("\n".join(foundations_lines) if foundations_lines else "  (none — run 'gowiki prefill' first)")
        )

        messages = prompt_assembler.build_messages(
            "ingest",
            user_msg,
            extra_context=extra_ctx,
        )

        # messages = prompt_assembler.build_messages(
        #     "ingest",
        #     (
        #         f"Ingest the following paper into the wiki. "
        #         f"Generate a complete wiki page and propose graph edges.\n\n"
        #         f"Paper metadata:\n{paper_context}"
        #     ),
        #     extra_context=f"Existing wiki slugs (for cross-linking): {sorted(existing_slugs)}",
        # )

        # Call LLM
        try:
            raw_response = llm_adapter.chat(messages, json_mode=True)
            result = llm_adapter.extract_json(raw_response)
        except Exception as exc:
            console.print(f"[red]LLM error for '{slug}': {exc}[/red]")
            continue

        # Validate minimal response shape
        if not isinstance(result, dict):
            console.print(f"[red]Unexpected LLM response shape for '{slug}'[/red]")
            continue

        # Use LLM-suggested slug if provided and sensible
        llm_slug = result.get("slug", "").strip()
        if llm_slug and llm_slug not in existing_slugs:
            slug = llm_slug

        # Build page content
        frontmatter: dict = result.get("frontmatter", {})
        frontmatter.setdefault("title", title)
        frontmatter.setdefault("slug", slug)
        if paper.get("arxiv_id"):
            frontmatter.setdefault("arxiv", paper["arxiv_id"])
        if paper.get("year"):
            frontmatter.setdefault("year", paper["year"])
        # Required fields per runtime/schema/entities.yaml — always set defaults
        frontmatter.setdefault("tags", [])
        frontmatter.setdefault("importance", 3)
        frontmatter.setdefault("date_added",
            datetime.now(timezone.utc).strftime("%Y-%m-%d"))
        frontmatter.setdefault("tldr", paper.get("abstract", "")[:200])
        # Normalise importance to 1-5 int
        try:
            imp = int(frontmatter["importance"])
            frontmatter["importance"] = max(1, min(5, imp))
        except (TypeError, ValueError):
            frontmatter["importance"] = 3

        body_raw = result.get("body", "")
        # body может прийти как dict {summary, contributions, ...} или как строка
        if isinstance(body_raw, dict):
            parts = []
            if body_raw.get("summary"):
                parts.append(f"## Summary\n\n{body_raw['summary']}")
            if body_raw.get("contributions"):
                items = "\n".join(f"- {c}" for c in body_raw["contributions"])
                parts.append(f"## Contributions\n\n{items}")
            if body_raw.get("limitations"):
                items = "\n".join(f"- {l}" for l in body_raw["limitations"])
                parts.append(f"## Limitations\n\n{items}")
            if body_raw.get("related_work_notes"):
                parts.append(f"## Related\n\n{body_raw['related_work_notes']}")
            body = "\n\n".join(parts)
        else:
            body = str(body_raw)
        if not body:
            body = f"## Summary\n\n{paper.get('abstract', '')}\n"


        page_content = _build_page_content(frontmatter, body)
        page_path = _wiki_root(project_root) / "papers" / f"{slug}.md"

        rec = safe_write.write_page(
            page_path,
            page_content,
            project_root=project_root,
            dry_run=dry_run,
            overwrite=False,
        )
        console.print(f"  [{rec.action}] {rec.path}")
        existing_slugs.add(slug)
        ingested.append(slug)

        # people/ — only for importance >= 4
        importance = frontmatter.get("importance", 3)
        authors_enriched = ss_data.get("authors_enriched", []) if ss_data else []
        if importance >= 4 and authors_enriched:
            _upsert_people_pages(
                project_root, authors_enriched, slug, title, dry_run
            )

        # citations.jsonl — stitch against already-ingested papers
        if ss_data.get("references"):
            _stitch_citation_graph(
                project_root, slug, ss_data["references"], dry_run
            )

        # methods/ — from LLM result
        _upsert_methods_pages(
            project_root, result.get("methods", []), slug, dry_run
        )

        # topics/ — update existing topic pages that match paper tags
        _update_topics_pages(
            project_root, slug, title,
            frontmatter.get("tags", []) or [],
            dry_run,
        )

        # Ingest concepts if proposed
        for concept in result.get("concepts", []):
            c_slug = concept.get("slug", "")
            c_title = concept.get("title", "")
            c_def = concept.get("definition", "")
            if not c_slug or not c_title:
                continue

            # Check if this concept matches an existing foundation
            foundation_hit = _find_similar_foundation(c_title, foundations_index, threshold=0.40)
            console.print(f"  [dim]foundation_match '{c_title}': {foundation_hit}[/dim]")
            if foundation_hit:
                f_slug, f_score = foundation_hit
                console.print(
                    f"  [dim]concept '{c_title}' → foundation '{f_slug}' "
                    f"(score={f_score:.2f}), adding derived_from edge[/dim]"
                )
                # Add derived_from edge instead of creating a concept page
                sanitized = _sanitize_edge(
                    from_slug=slug,
                    to_id=f"foundations/{f_slug}",
                    edge_type="derived_from",
                    confidence="medium",
                    evidence=f"concept '{c_title}' matches foundation '{f_slug}'",
                    project_root=project_root,
                )
                if sanitized and not dry_run:
                    _add_edge(
                        project_root,
                        from_id=sanitized[0],
                        to_id=sanitized[1],
                        edge_type=sanitized[2],
                        confidence=sanitized[3],
                        evidence=sanitized[4],
                    )
                elif sanitized and dry_run:
                    console.print(f"  [dry-run] add-edge {sanitized[0]} → {sanitized[1]} (derived_from)")
                continue

            # No foundation match — create/update concept page
            c_path = _wiki_root(project_root) / "concepts" / f"{c_slug}.md"
            if c_path.exists():
                # Append paper to existing concept's key_papers
                _append_key_paper_to_concept(c_path, slug, project_root, dry_run)
            else:
                c_fm = {"title": c_title, "slug": c_slug, "maturity": "emerging", "tags": [], "key_papers": [f"[[{slug}]]"]}
                c_body = f"## Definition\n\n{c_def}\n\n## Key papers\n\n- [[{slug}]]\n"
                c_rec = safe_write.write_page(
                    c_path,
                    _build_page_content(c_fm, c_body),
                    project_root=project_root,
                    dry_run=dry_run,
                    overwrite=False,
                )
                console.print(f"  [{c_rec.action}] {c_rec.path}")

        # Add proposed edges
        for edge in result.get("edges", []):
            sanitized = _sanitize_edge(
                from_slug=slug,
                to_id=edge.get("to", ""),
                edge_type=edge.get("type", "builds_on"),
                confidence=_weight_to_confidence(edge.get("confidence") or edge.get("weight")),
                evidence=edge.get("evidence", "") or edge.get("note") or "",
                project_root=project_root,
            )
            if sanitized is None:
                continue  # invalid edge, already warned
            from_id, to_id, edge_type, confidence, evidence = sanitized
            if dry_run:
                console.print(f"  [dry-run] add-edge {from_id} → {to_id} ({edge_type})")
                continue
            _add_edge(project_root, from_id=from_id, to_id=to_id,
                edge_type=edge_type, confidence=confidence, evidence=evidence,)
            
        # Append Obsidian wikilinks (Relations section) to the page
        if not dry_run:
            relations = _build_wikilinks_section(project_root, slug)
            if relations:
                existing_content = page_path.read_text(encoding="utf-8")
                if "## Relations" not in existing_content:
                    page_path.write_text(
                        existing_content.rstrip() + "\n" + relations,
                        encoding="utf-8",
                    )
                    console.print(f"  [dim]wikilinks → {len(relations.splitlines())-2} edges[/dim]")

    # Post-ingest maintenance
    n = len(ingested)
    if n > 0:
        console.print(f"\n[bold green]Ingested {n} paper(s).[/bold green]")
        if not dry_run:
            _rebuild_index(project_root)
            _log(project_root, f"ingest | {n} papers ingested: {', '.join(ingested)}")
    else:
        console.print("[dim]No new papers ingested.[/dim]")

    # Print audit trail
    for rec in safe_write.get_audit():
        if rec.action not in {"skip"}:
            console.print(f"  [dim]{rec.action}[/dim] {rec.path}")


def _looks_like_arxiv_id(s: str) -> bool:
    """Return True if s looks like an arXiv ID (e.g. '2301.07401')."""
    import re
    return bool(re.match(r"^\d{4}\.\d{4,5}(v\d+)?$", s.strip()))


def _fetch_arxiv_metadata(ids: list[str]) -> list[dict[str, Any]]:
    """Fetch metadata for a list of arXiv IDs using the arxiv library."""
    try:
        import arxiv  # type: ignore
    except ImportError:
        console.print("[red]arxiv library not installed. Run: pip install arxiv[/red]")
        return []

    client = arxiv.Client()
    search = arxiv.Search(id_list=ids)
    papers = []
    try:
        for result in client.results(search):
            arxiv_id = result.entry_id.split("/abs/")[-1]
            arxiv_id = arxiv_id.split("v")[0]  # strip version
            papers.append({
                "title": result.title.strip(),
                "abstract": result.summary.strip(),
                "authors": [a.name for a in result.authors],
                "arxiv_id": arxiv_id,
                "arxiv_url": result.entry_id,
                "year": result.published.year if result.published else None,
                "category": result.primary_category or "",
            })
    except Exception as exc:
        console.print(f"[red]arXiv fetch error: {exc}[/red]")
    return papers


def _extract_pdf_text(pdf_path: Path) -> str:
    """Extract text from a PDF using pymupdf (fitz)."""
    try:
        import fitz  # pymupdf  # type: ignore
        doc = fitz.open(str(pdf_path))
        pages = []
        for page in doc:
            pages.append(page.get_text())
        return "\n".join(pages)
    except ImportError:
        console.print("[yellow]pymupdf not installed; PDF text extraction skipped.[/yellow]")
        return ""
    except Exception as exc:
        console.print(f"[yellow]PDF extraction failed: {exc}[/yellow]")
        return ""
    

def _parse_pdf_metadata(text: str, pdf_path: Path) -> dict:
    """Extract title, abstract, authors and year from raw PDF text.

    Strategy:
    1. Title  — first non-empty line of the PDF (usually the title on page 1)
               filtered for lines that look like section headers or are too short.
    2. Abstract — text between 'abstract' keyword and next section header.
    3. Authors — lines between title and abstract that look like author names.
    4. Year   — first 4-digit year found in the first 500 chars.
    """
    import re

    lines = [l.strip() for l in text.split("\n") if l.strip()]

    # ---- Title: first substantive line (len > 10, not all-caps acronym, not a number) ----
    title = pdf_path.stem.replace("-", " ").replace("_", " ")  # fallback
    for line in lines[:20]:
        # Skip lines that look like page numbers, URLs, emails, single words
        if len(line) < 10:
            continue
        if re.match(r"^(https?://|arXiv|doi:|\d+|\w+@)", line, re.I):
            continue
        # Likely a title if it has multiple words and mixed case or all-cap
        if len(line.split()) >= 3:
            title = line
            break

    # ---- Year: first 4-digit year (19xx or 20xx) in first 2000 chars ----
    year_match = re.search(r"\b(19|20)\d{2}\b", text[:2000])
    year = int(year_match.group(0)) if year_match else datetime.now(timezone.utc).year

    # ---- Abstract: text between 'Abstract' header and next section ----
    abstract = ""
    abs_match = re.search(
        r"\bAbstract[\s\.:]{0,3}\n?(.*?)(?:\n\s*(?:1\.?\s+Introduction|Introduction|1\s+Introduction|Keywords|Index Terms))",
        text, re.DOTALL | re.IGNORECASE
    )
    if abs_match:
        abstract = re.sub(r"\s+", " ", abs_match.group(1)).strip()
    if not abstract:
        # Fallback: skip first ~500 chars (title/authors area), take next 1500
        skip = min(500, len(text))
        abstract = re.sub(r"\s+", " ", text[skip:skip + 1500]).strip()

    # ---- Authors: lines between title line and abstract (heuristic) ----
    authors: list[str] = []
    title_idx = next((i for i, l in enumerate(lines) if title in l), -1)
    abs_idx = next((i for i, l in enumerate(lines) if re.search(r"\bAbstract\b", l, re.I)), -1)
    if title_idx != -1 and abs_idx != -1 and abs_idx > title_idx:
        candidate_lines = lines[title_idx + 1: abs_idx]
        for cl in candidate_lines[:8]:
            # Author lines: capitalised words, possibly with commas, no numbers
            if re.match(r"^[A-Z][a-z]+", cl) and not re.search(r"\d{4}", cl) and len(cl) < 120:
                authors.append(cl)

    return {
        "title": title,
        "abstract": abstract[:3000],
        "authors": authors,
        "arxiv_id": "",
        "year": year,
    }


# ---------------------------------------------------------------------------
# init_cmd
# ---------------------------------------------------------------------------

def init_cmd(topic: str, project_root: Path) -> None:
    """Initialise a wiki for *topic*: build topic + Summary pages from existing wiki state.

    Workflow:
    1. Read existing wiki/papers/, wiki/concepts/, wiki/foundations/
    2. Call LLM with skill 'init' to produce:
       - wiki/topics/{slug}.md  — navigational topic hub
       - wiki/Summary/{slug}.md — prose overview synthesised from ingested papers
    3. Rebuild index
    4. Log to wiki/log.md

    Does NOT auto-ingest or auto-discover. Run those first, then init.
    """
    from rich.panel import Panel

    safe_write.clear_audit()
    wiki_root = _wiki_root(project_root)
    slug = _slug(topic, project_root)

    console.print(f"[bold cyan]init[/bold cyan] topic={topic!r} slug={slug!r}")

    # ------------------------------------------------------------------ #
    # 1. Gather existing wiki context
    # ------------------------------------------------------------------ #
    index_text = ""
    index_path = wiki_root / "index.md"
    if index_path.exists():
        index_text = index_path.read_text(encoding="utf-8")

    # Collect relevant pages: papers, concepts, foundations that mention
    # any keyword from the topic
    keywords = [w.lower() for w in topic.split() if len(w) > 3]
    relevant_pages: list[str] = []

    for kind in ("papers", "concepts", "foundations", "methods"):
        kind_dir = wiki_root / kind
        if not kind_dir.exists():
            continue
        for md in sorted(kind_dir.glob("*.md")):
            text = md.read_text(encoding="utf-8", errors="ignore")
            text_lower = text.lower()
            if any(kw in text_lower for kw in keywords):
                # Include frontmatter + first 600 chars of body
                relevant_pages.append(
                    f"### {kind}/{md.stem}\n" + text[:800]
                )
            if len(relevant_pages) >= 30:  # cap context size
                break

    context = (
        f"## Wiki index\n\n{index_text[:2000]}\n\n"
        f"## Relevant pages ({len(relevant_pages)} found)\n\n"
        + "\n---\n".join(relevant_pages[:20])
    )

    # ------------------------------------------------------------------ #
    # 2. Load skill and call LLM
    # ------------------------------------------------------------------ #
    try:
        skill_spec = skill_loader.load("init", skills_root=project_root / "skills")
    except FileNotFoundError:
        skill_spec = "Generate a topic hub page and a Summary page for the given topic."

    user_content = (
        f"Topic: {topic!r}\n"
        f"Slug: {slug!r}\n\n"
        f"Generate two wiki pages:\n"
        f"1. wiki/topics/{slug}.md — navigational hub listing all related papers, "
        f"concepts, methods, open problems\n"
        f"2. wiki/Summary/{slug}.md — prose research overview synthesised from "
        f"the ingested papers\n\n"
        f"Return JSON:\n"
        f'{{\n'
        f'  "topic_page": {{"frontmatter": {{...}}, "body": "markdown string"}},\n'
        f'  "summary_page": {{"frontmatter": {{...}}, "body": "markdown string"}}\n'
        f'}}'
    )

    messages = [
        {"role": "system", "content": (
            f"{prompt_assembler._RUNTIME_CONTRACT}\n\n"
            f"---\n\n## Skill: /init\n\n{skill_spec}\n\n"
            f"---\n\n## Current wiki context\n\n{context}"
        )},
        {"role": "user", "content": user_content},
    ]

    console.print("[cyan]Calling LLM to generate topic + summary pages...[/cyan]")
    raw = llm_adapter.chat(messages, json_mode=True)

    try:
        result = llm_adapter.extract_json(raw)
        # src/gowiki/commands/phase1.py
        console.print(f"  [dim]keys in result: {list(result.keys())}[/dim]")
        console.print(f"  [dim]concepts: {result.get('concepts')}[/dim]")
        console.print(f"  [dim]methods:  {result.get('methods')}[/dim]")
    except ValueError:
        # Retry with repair prompt
        repair = prompt_assembler.build_repair_prompt(raw, "JSON parse failed")
        raw2 = llm_adapter.chat(messages + repair, json_mode=True)
        try:
            result = llm_adapter.extract_json(raw2)
        except ValueError:
            console.print("[red]LLM returned invalid JSON twice. Aborting init.[/red]")
            safe_write.append_log(wiki_root, "init", f"FAILED | {topic} | JSON parse error")
            return

    # ------------------------------------------------------------------ #
    # 3. Write topic page
    # ------------------------------------------------------------------ #
    topics_dir = wiki_root / "topics"
    topics_dir.mkdir(exist_ok=True)
    topic_data = result.get("topic_page", {})

    if topic_data:
        t_fm: dict = topic_data.get("frontmatter", {})
        t_fm.setdefault("title", topic)
        t_fm.setdefault("slug", slug)
        t_fm.setdefault("kind", "topic")
        t_fm.setdefault("tags", keywords)
        t_body = topic_data.get("body", f"## Overview\n\nTopic: {topic}\n")
        if isinstance(t_body, dict):
            t_body = "\n\n".join(
                f"## {k.replace('_',' ').title()}\n\n{v}"
                for k, v in t_body.items() if v
            )
        t_path = topics_dir / f"{slug}.md"
        rec = safe_write.write_page(
            t_path, _build_page_content(t_fm, t_body),
            project_root=project_root, overwrite=True,
        )
        console.print(f"  [{rec.action}] topics/{slug}.md")
    else:
        console.print("[yellow]No topic_page in LLM response — skipping topics page[/yellow]")

    # ------------------------------------------------------------------ #
    # 4. Write Summary page
    # ------------------------------------------------------------------ #
    summary_dir = wiki_root / "Summary"
    summary_dir.mkdir(exist_ok=True)
    summary_data = result.get("summary_page", {})

    if summary_data:
        s_fm: dict = summary_data.get("frontmatter", {})
        s_fm.setdefault("title", f"{topic}: Research Overview")
        s_fm.setdefault("slug", f"{slug}-overview")
        s_fm.setdefault("scope", "overview")
        s_fm.setdefault("key_topics", [])
        s_fm.setdefault("topic", slug)
        s_fm.setdefault("date", datetime.now(timezone.utc).strftime("%Y-%m-%d"))
        s_body = summary_data.get("body", f"## Overview\n\nSummary for: {topic}\n")
        if isinstance(s_body, dict):
            s_body = "\n\n".join(
                f"## {k.replace('_',' ').title()}\n\n{v}"
                for k, v in s_body.items() if v
            )
        s_path = summary_dir / f"{slug}-overview.md"
        rec = safe_write.write_page(
            s_path, _build_page_content(s_fm, s_body),
            project_root=project_root, overwrite=True,
        )
        console.print(f"  [{rec.action}] Summary/{slug}-overview.md")
    else:
        console.print("[yellow]No summary_page in LLM response — skipping Summary page[/yellow]")

    # ------------------------------------------------------------------ #
    # 4b. Edges: topic → relevant pages
    # ------------------------------------------------------------------ #
    for page_str in relevant_pages:
        first_line = page_str.splitlines()[0]          # "### papers/some-slug"
        parts = first_line.replace("### ", "").split("/")
        if len(parts) != 2:
            continue
        entity_dir, entity_slug = parts[0], parts[1]
        _add_edge(
            project_root,
            from_id=f"topics/{slug}",
            to_id=f"{entity_dir}/{entity_slug}",
            edge_type="builds_on",
            confidence="medium",
            evidence=f"topic '{topic}' synthesised from this page",
        )

    # ------------------------------------------------------------------ #
    # 5. Rebuild index + log
    # ------------------------------------------------------------------ #
    _rebuild_index(project_root)
    safe_write.append_log(
        wiki_root, "init",
        f"topic={topic!r} | "
        f"topics/{slug}.md + Summary/{slug}-overview.md | "
        f"{len(relevant_pages)} source pages"
    )

    console.print(Panel(
        f"[green]init complete[/green]\n\n"
        f"  [bold]wiki/topics/{slug}.md[/bold]\n"
        f"  [bold]wiki/Summary/{slug}-overview.md[/bold]\n\n"
        f"Next steps:\n"
        f"  gowiki ask \"What are the main {topic} approaches?\"\n"
        f"  gowiki edit \"expand methods section in topics/{slug}\"",
        title="init", border_style="green",
    ))


# ---------------------------------------------------------------------------
# ideate_cmd
# ---------------------------------------------------------------------------

def ideate_cmd(
    topic: str,
    project_root: Path,
    limit: int = 5,
    dry_run: bool = False,
    verbose: bool = False,
) -> None:
    """
    Generate research ideas grounded in the current wiki state and save them
    to wiki/ideas/{slug}.md.

    Steps:
      1. Collect relevant pages (papers, concepts, topics, Summary) by keyword match
      2. Expand with graph neighbours (one hop via edges.jsonl)
      3. Call LLM with 'ideate' skill — returns a list of idea objects
      4. Write each idea to wiki/ideas/{slug}.md
    """
    wiki_root = _wiki_root(project_root)
    ideas_dir = wiki_root / "ideas"
    ideas_dir.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------------ #
    # 1. Keyword match across all entity dirs
    # ------------------------------------------------------------------ #
    query_keywords = _tokenize_query(topic)
    if verbose:
        console.print(f"[dim]Keywords:[/dim] {query_keywords}")

    relevant: list[tuple[int, str, Path]] = []
    for entity_dir in ["papers", "concepts", "methods", "topics", "foundations", "Summary"]:
        dir_path = wiki_root / entity_dir
        if not dir_path.exists():
            continue
        for page_path in dir_path.glob("*.md"):
            try:
                fm, body = _read_wiki_page(page_path)
            except OSError:
                continue
            combined = " ".join([
                (fm.get("title", "") or "").lower(),
                " ".join(fm.get("tags", []) or []).lower(),
                page_path.stem.replace("-", " "),
                body[:600].lower(),
            ])
            score = sum(1 for kw in query_keywords if kw in combined)
            if score > 0:
                relevant.append((score, page_path.stem, page_path))

    relevant.sort(key=lambda x: -x[0])
    top_pages = relevant[:15]

    if verbose:
        console.print(f"[dim]Relevant pages:[/dim] {[s for _, s, _ in top_pages]}")

    if not top_pages:
        console.print("[yellow]No relevant wiki pages found. Run `gowiki ingest` first.[/yellow]")
        return

    # ------------------------------------------------------------------ #
    # 2. Graph expansion — one hop
    # ------------------------------------------------------------------ #
    edges = _read_edges_jsonl(project_root)
    top_slugs = {s for _, s, _ in top_pages}
    neighbor_slugs: set[str] = set()
    for edge in edges:
        frm = (edge.get("from") or "").split("/")[-1]
        to  = (edge.get("to")   or "").split("/")[-1]
        if frm in top_slugs:
            neighbor_slugs.add(to)
        elif to in top_slugs:
            neighbor_slugs.add(frm)

    # ------------------------------------------------------------------ #
    # 3. Build wiki context string
    # ------------------------------------------------------------------ #
    page_contents: dict[str, str] = {}
    for _, slug, path in top_pages:
        try:
            page_contents[slug] = path.read_text(encoding="utf-8")[:2000]
        except OSError:
            pass

    for nslug in list(neighbor_slugs)[:8]:
        if nslug in page_contents:
            continue
        for edir in ["papers", "concepts", "methods", "topics", "foundations"]:
            npath = wiki_root / edir / f"{nslug}.md"
            if npath.exists():
                try:
                    page_contents[nslug] = npath.read_text(encoding="utf-8")[:1500]
                except OSError:
                    pass
                break

    # Relevant edges for context
    relevant_edges = [
        f"{e['from']} --{e['type']}--> {e['to']} ({e.get('confidence','?')})"
        for e in edges
        if (e.get("from", "").split("/")[-1] in top_slugs
            or e.get("to", "").split("/")[-1] in top_slugs)
    ][:20]

    wiki_context = "\n\n---\n\n".join(
        f"## {slug}\n{content}"
        for slug, content in page_contents.items()
    )
    if relevant_edges:
        wiki_context += "\n\n---\n\n## Graph edges\n" + "\n".join(relevant_edges)

    # ------------------------------------------------------------------ #
    # 4. Call LLM
    # ------------------------------------------------------------------ #
    console.print(f"[cyan]Generating up to {limit} research ideas for:[/cyan] {topic}")

    user_msg = (
        f"You are a research assistant analysing a collection of papers about '{topic}'.\n"
        f"Based on the wiki pages and graph edges below, identify {limit} concrete, "
        f"novel research ideas that:\n"
        f"  - Fill an obvious gap not addressed by any existing paper\n"
        f"  - Combine methods or concepts from 2+ papers in a new way\n"
        f"  - Challenge or extend a finding from one of the papers\n\n"
        f"Return a JSON object with key 'ideas': a list of up to {limit} objects, each with:\n"
        f"  slug         (str, url-safe, e.g. 'combine-soup-conformance-realtime')\n"
        f"  title        (str)\n"
        f"  hypothesis   (str, 2-4 sentences: what you propose and why it might work)\n"
        f"  novelty      (str, 1-2 sentences: what makes it different from existing work)\n"
        f"  origin_gaps  (list of slugs from the wiki that motivated this idea)\n"
        f"  origin_papers (list of paper slugs this idea builds on)\n"
        f"  tags         (list of str)\n"
        f"  priority     (int 1-5, 5=most promising)\n"
        f"  novelty_score (int 1-5)\n"
        f"  target_venue (str or null, e.g. 'BPM 2026', 'ICPM 2026')\n\n"
        f"  open_questions (list of str, 2-4 конкретных вопроса которые нужно решить)\n\n"
        f"Wiki context:\n\n{wiki_context}"
    )

    messages = prompt_assembler.build_messages("ask", user_msg)

    try:
        raw = llm_adapter.chat(messages, json_mode=True)
        result = llm_adapter.extract_json(raw)
    except Exception as exc:
        console.print(f"[red]LLM error: {exc}[/red]")
        return

    if not isinstance(result, dict):
        console.print("[red]Unexpected LLM response format.[/red]")
        return

    ideas = result.get("ideas", [])
    if not ideas:
        console.print("[yellow]LLM returned no ideas.[/yellow]")
        return

    # ------------------------------------------------------------------ #
    # 5. Write idea pages
    # ------------------------------------------------------------------ #
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    written = 0

    for idea in ideas:
        i_slug   = (idea.get("slug") or "").strip()
        i_title  = (idea.get("title") or "").strip()
        if not i_slug or not i_title:
            continue

        i_slug = textutil.slugify(i_slug)

        # Build origin_gaps: keep only slugs that resolve to an existing page
        origin_gaps: list[str] = []
        for g in (idea.get("origin_gaps") or []):
            g = str(g).strip()
            for edir in ["concepts", "topics", "foundations", "methods"]:
                if (wiki_root / edir / f"{g}.md").exists():
                    origin_gaps.append(f"{edir}/{g}")
                    break

        origin_papers: list[str] = []
        for p in (idea.get("origin_papers") or []):
            p = str(p).strip()
            if (wiki_root / "papers" / f"{p}.md").exists():
                origin_papers.append(f"[[{p}]]")

        fm: dict = {
            "title":        i_title,
            "slug":         i_slug,
            "status":       "proposed",
            "origin":       f"ideate on '{topic}' — {today}",
            "origin_gaps":  origin_gaps,
            "tags":         idea.get("tags") or [],
            "priority":     min(5, max(1, int(idea.get("priority") or 3))),
            "novelty_score": min(5, max(1, int(idea.get("novelty_score") or 3))),
            "target_venue": idea.get("target_venue") or None,
            "date_proposed": today,
        }
        # Remove None values so YAML is clean
        fm = {k: v for k, v in fm.items() if v is not None}

        hypothesis  = (idea.get("hypothesis") or "").strip()
        novelty_txt = (idea.get("novelty") or "").strip()

        body_parts = []
        if hypothesis:
            body_parts.append(f"## Hypothesis\n\n{hypothesis}")
        if novelty_txt:
            body_parts.append(f"## Why it's novel\n\n{novelty_txt}")
        if origin_papers:
            body_parts.append("## Relevant papers\n\n" + "\n".join(f"- {p}" for p in origin_papers))
        open_qs = idea.get("open_questions") or []
        if open_qs:
            qs_text = "\n".join(f"- {q}" for q in open_qs)
            body_parts.append(f"## Open questions\n\n{qs_text}")
        else:
            body_parts.append("## Open questions\n\n(to be filled)")
        body = "\n\n".join(body_parts) + "\n"

        i_path = ideas_dir / f"{i_slug}.md"
        rec = safe_write.write_page(
            i_path,
            _build_page_content(fm, body),
            project_root=project_root,
            dry_run=dry_run,
            overwrite=False,
        )
        console.print(f"  [{rec.action}] ideas/{i_slug}.md  (priority={fm['priority']}, novelty={fm['novelty_score']})")
        written += 1
        if not dry_run and rec.action != "skip":
            # idea → origin papers
            for p_link in origin_papers:
                p_slug = p_link.strip("[]")
                _add_edge(
                    project_root,
                    from_id=f"ideas/{i_slug}",
                    to_id=f"papers/{p_slug}",
                    edge_type="builds_on",
                    confidence="medium",
                    evidence=f"idea derived from paper during ideate on '{topic}'",
                )
            # idea → origin gaps (concepts/ topics/ foundations/)
            for gap in origin_gaps:
                _add_edge(
                    project_root,
                    from_id=f"ideas/{i_slug}",
                    to_id=gap,
                    edge_type="derived_from",
                    confidence="medium",
                    evidence=f"idea addresses gap in '{gap}'",
                )

    console.print(f"\n[bold green]{written} idea(s) saved to wiki/ideas/[/bold green]")
    console.print("[dim]Next: review ideas, then `gowiki edit` to refine or add experiments.[/dim]")


# ---------------------------------------------------------------------------
# discover_cmd
# ---------------------------------------------------------------------------

def discover_cmd(
    query: str,
    project_root: Path,
    limit: int = 20,
    output: str | None = None,
) -> None:
    """Search arXiv for papers relevant to *query*, rank, and write a shortlist."""
    try:
        import arxiv  # type: ignore
    except ImportError:
        console.print("[red]arxiv library not installed. Run: pip install arxiv[/red]")
        raise SystemExit(1)

    # Categories from env
    categories_raw = os.environ.get("ARXIV_CATEGORIES", "cs.LG,cs.CL,cs.AI,cs.CV,stat.ML")
    categories = [c.strip() for c in categories_raw.split(",") if c.strip()]

    console.print(f"[cyan]Searching arXiv for:[/cyan] {query!r}")
    console.print(f"[dim]Categories: {', '.join(categories)} | Limit: {limit}[/dim]")

    client = arxiv.Client()
    search = arxiv.Search(
        query=query,
        max_results=limit,
        sort_by=arxiv.SortCriterion.Relevance,
    )

    raw_results: list[dict[str, Any]] = []
    try:
        for result in client.results(search):
            arxiv_id = result.entry_id.split("/abs/")[-1]
            arxiv_id_clean = arxiv_id.rsplit("v", 1)[0] if "v" in arxiv_id.split("/")[-1] else arxiv_id
            raw_results.append({
                "title": result.title.strip(),
                "abstract": result.summary.strip(),
                "authors": [a.name for a in result.authors],
                "arxiv_url": result.entry_id,
                "arxiv_id": arxiv_id_clean,
                "year": result.published.year if result.published else None,
                "category": result.primary_category or "",
            })
    except Exception as exc:
        console.print(f"[red]arXiv search error: {exc}[/red]")
        raise SystemExit(1)

    if not raw_results:
        console.print("[yellow]No results from arXiv.[/yellow]")
        return

    # Dedup against existing wiki pages
    existing_slugs = _existing_paper_slugs(project_root)
    candidates: list[dict] = []
    for paper in raw_results:
        slug = _slug(paper["title"], project_root)
        if slug in existing_slugs:
            console.print(f"[dim]Already ingested, skipping:[/dim] {slug}")
            continue
        paper["slug"] = slug
        candidates.append(paper)

    if not candidates:
        console.print("[yellow]All discovered papers are already in the wiki.[/yellow]")
        return

    # LLM ranking: pass skill 'discover' + candidates + query
    candidates_json = json.dumps(candidates, ensure_ascii=False, indent=2)
    messages = prompt_assembler.build_messages(
        "discover",
        (
            f"Rank the following papers by relevance to the query: {query!r}\n\n"
            f"Return JSON with keys: 'shortlist' (array of paper objects, each with "
            f"'arxiv_id', 'title', 'year', 'relevance_score' (0.0–1.0), 'rationale'). "
            f"Sort descending by relevance_score.\n\n"
            f"Papers:\n{candidates_json}"
        ),
        extra_context=f"Query: {query}",
    )

    shortlist: list[dict] = candidates  # fallback if LLM fails
    try:
        raw_response = llm_adapter.chat(messages, json_mode=True)
        llm_result = llm_adapter.extract_json(raw_response)
        if isinstance(llm_result, dict) and "shortlist" in llm_result:
            shortlist = llm_result["shortlist"]
        elif isinstance(llm_result, list):
            shortlist = llm_result
    except Exception as exc:
        console.print(f"[yellow]LLM ranking failed ({exc}); using raw arXiv order.[/yellow]")

    # Write shortlist JSON
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    discovered_dir = project_root / "raw" / "discovered"
    discovered_dir.mkdir(parents=True, exist_ok=True)
    out_path = Path(output) if output else discovered_dir / f"arxiv-{timestamp}.json"
    try:
        out_path.write_text(json.dumps(shortlist, indent=2, ensure_ascii=False), encoding="utf-8")
        console.print(f"[green]Shortlist written to:[/green] {out_path}")
    except OSError as exc:
        console.print(f"[red]Failed to write shortlist: {exc}[/red]")

    # Rich table
    table = Table(title=f"Discover: {query!r}", show_lines=True)
    table.add_column("arXiv ID", style="cyan", no_wrap=True)
    table.add_column("Title")
    table.add_column("Year", style="dim", width=6)
    table.add_column("Score", style="green", width=7)
    for paper in shortlist[:limit]:
        score = paper.get("relevance_score", "—")
        score_str = f"{score:.2f}" if isinstance(score, float) else str(score)
        table.add_row(
            paper.get("arxiv_id", ""),
            (paper.get("title") or "")[:70],
            str(paper.get("year", "")),
            score_str,
        )
    console.print(table)

    # Download PDFs for shortlisted papers
    raw_papers_dir = project_root / "raw" / "papers"
    pdf_ok, pdf_fail, pdf_skip = 0, 0, 0
    console.print(f"\n[cyan]Downloading PDFs...[/cyan]")
    for paper in shortlist:
        aid = paper.get("arxiv_id", "") or ""
        if not aid:
            pdf_skip += 1
            continue
        pdf_path = raw_papers_dir / f"{aid}.pdf"
        if pdf_path.exists():
            console.print(f"  [dim]already have {aid}.pdf[/dim]")
            pdf_skip += 1
            continue
        console.print(f"  [dim]↓ {aid}...[/dim]", end=" ")
        result_path = _download_arxiv_pdf(aid, raw_papers_dir)
        if result_path:
            size_kb = result_path.stat().st_size // 1024
            console.print(f"[green]ok[/green] ({size_kb} KB)")
            pdf_ok += 1
        else:
            console.print(f"[yellow]failed[/yellow]")
            pdf_fail += 1
    console.print(
        f"  PDFs: [green]{pdf_ok} downloaded[/green], "
        f"[dim]{pdf_skip} skipped[/dim], "
        f"[yellow]{pdf_fail} failed[/yellow]"
    )

    # Log
    _log(project_root, f"discover | query={query!r} | found={len(shortlist)} | output={out_path.name}")

    

def _download_arxiv_pdf(arxiv_id: str, dest_dir: Path) -> Path | None:
    """Download PDF from arXiv to dest_dir/<arxiv_id>.pdf. Returns path or None."""
    import urllib.request, urllib.error
    dest_dir.mkdir(parents=True, exist_ok=True)
    pdf_path = dest_dir / f"{arxiv_id}.pdf"
    if pdf_path.exists():
        return pdf_path  # уже скачан
    url = f"https://arxiv.org/pdf/{arxiv_id}"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "gowiki/1.0"})
        with urllib.request.urlopen(req, timeout=30) as resp:
            pdf_path.write_bytes(resp.read())
        return pdf_path
    except Exception as exc:
        return None

# ---------------------------------------------------------------------------
# ask_cmd
# ---------------------------------------------------------------------------

def ask_cmd(
    query: str,
    project_root: Path,
    verbose: bool = False,
) -> None:
    """Answer a question grounded in the wiki knowledge base."""
    wiki_root = _wiki_root(project_root)

    # Step 1: Build wiki context - index.md + relevant pages
    index_path = wiki_root / "index.md"
    index_text = index_path.read_text(encoding="utf-8") if index_path.exists() else ""

    # Step 2: Keyword relevance - tokenize query
    query_keywords = _tokenize_query(query)
    if verbose:
        console.print(f"[dim]Keywords:[/dim] {query_keywords}")

    # Find pages where keywords appear in title/tags/slug
    relevant_slugs: list[tuple[int, str, Path]] = []  # (score, slug, path)
    for entity_dir in ["papers", "concepts", "topics", "methods", "foundations"]:
        dir_path = wiki_root / entity_dir
        if not dir_path.exists():
            continue
        for page_path in dir_path.glob("*.md"):
            fm, body = _read_wiki_page(page_path)
            title_lower = (fm.get("title", "") or "").lower()
            tags = " ".join(fm.get("tags", []) or []).lower()
            slug_text = page_path.stem.replace("-", " ")
            combined = f"{title_lower} {tags} {slug_text} {body[:500].lower()}"
            score = sum(1 for kw in query_keywords if kw in combined)
            if score > 0:
                relevant_slugs.append((score, page_path.stem, page_path))

    # Sort descending by score, take top N
    relevant_slugs.sort(key=lambda x: -x[0])
    top_pages = relevant_slugs[:10]

    if verbose:
        console.print(f"[dim]Relevant pages:[/dim] {[s for _, s, _ in top_pages]}")

    # Step 3: Load top pages + graph neighbors
    edges = _read_edges_jsonl(project_root)
    page_contents: dict[str, str] = {}

    for _, slug, path in top_pages:
        try:
            page_contents[slug] = path.read_text(encoding="utf-8")
        except OSError:
            pass

    # Expand with graph neighbors (one hop)
    neighbor_slugs: set[str] = set()
    for _, slug, _ in top_pages:
        for edge in edges:
            frm = (edge.get("from") or "").split("/")[-1]
            to = (edge.get("to") or "").split("/")[-1]
            if frm == slug:
                neighbor_slugs.add(to)
            elif to == slug:
                neighbor_slugs.add(frm)

    for nslugs in list(neighbor_slugs)[:5]:
        if nslugs in page_contents:
            continue
        for entity_dir in ["papers", "concepts", "topics", "methods", "foundations"]:
            npath = wiki_root / entity_dir / f"{nslugs}.md"
            if npath.exists():
                try:
                    page_contents[nslugs] = npath.read_text(encoding="utf-8")
                except OSError:
                    pass
                break

    # Step 4: Build context string
    wiki_context_parts = [f"## wiki/index.md\n{index_text[:3000]}"]
    for slug, content in page_contents.items():
        wiki_context_parts.append(f"## wiki/.../{slug}.md\n{content[:2000]}")
    wiki_context = "\n\n---\n\n".join(wiki_context_parts)

    # Step 5: Call LLM with 'ask' skill
    messages = prompt_assembler.build_messages(
        "ask",
        (
            f"Answer the following question using ONLY the wiki pages provided in the context. "
            f"Do not fabricate facts not present in the wiki. "
            f"Return JSON with keys: 'answer' (str), 'sources' (list of slug strings, e.g. ['relign-tool-model-repair', 'soup-simplifying-event']), "
            f"'gaps' (list of missing topics not covered in the wiki).\n\n"
            f"Question: {query}"
        ),
        extra_context=wiki_context,
    )

    try:
        raw_response = llm_adapter.chat(messages, json_mode=True)
        result = llm_adapter.extract_json(raw_response)
    except Exception as exc:
        console.print(f"[red]LLM error: {exc}[/red]")
        return

    if not isinstance(result, dict):
        console.print("[red]Unexpected LLM response format.[/red]")
        return

    answer = result.get("answer", "No answer produced.")
    sources = result.get("sources", [])
    gaps = result.get("gaps", [])

    # Step 6: Rich output
    console.print(Panel(answer, title=f"[bold]Answer:[/bold] {query[:60]}", border_style="green"))

    sources_clean = [s for s in sources if s and isinstance(s, str)]
    # print(sources_clean)
    if sources_clean:
        console.print("\n[bold]Sources:[/bold]")
        for s in sources_clean:
            console.print(s)

    if gaps:
        console.print("\n[bold yellow]Knowledge gaps (consider ingesting):[/bold yellow]")
        for gap in gaps:
            console.print(f"  • {gap}")
        console.print("\n[dim]Tip: Run `gowiki discover '<topic>'` or `gowiki ingest <arXiv-ID>` to fill gaps.[/dim]")

    # Log
    _log(project_root, f"ask | {query[:80]} | sources={len(sources)}")


def _tokenize_query(query: str) -> list[str]:
    """Extract meaningful lowercase tokens from a query string.

    Unicode-aware — Russian queries produce tokens instead of an empty list.
    """
    return textutil.tokenize_query(query)


# ---------------------------------------------------------------------------
# check_cmd
# ---------------------------------------------------------------------------

def check_cmd(
    project_root: Path,
    fix: bool = False,
    json_output: bool = False,
) -> int:
    """Run wiki lint via tools/lint.py.

    Returns the exit code from the lint subprocess.
    """
    py = _python_bin(project_root)
    wiki_root = _wiki_root(project_root)
    # Resolve lint.py relative to this package — works regardless of project_root
    lint_script = Path(__file__).resolve().parent.parent / "tools" / "lint.py"
    if not lint_script.exists():
        # fallback: look inside project_root (for editable installs run from repo)
        lint_script = project_root / "src" / "gowiki" / "tools" / "lint.py"

    cmd = [py, str(lint_script), "--wiki-dir", str(wiki_root)]
    if fix:
        cmd.append("--fix")
    if json_output:
        cmd.append("--json")

    console.print(f"[cyan]Running wiki lint...[/cyan] ({'fix' if fix else 'report'} mode)")

    result = subprocess.run(cmd, capture_output=False, text=True, cwd=project_root)

    if not json_output:
        if result.returncode == 0:
            console.print("[green]✓ Wiki lint passed.[/green]")
        else:
            console.print(f"[red]✗ Lint found issues (exit code {result.returncode}).[/red]")

    return result.returncode


# ---------------------------------------------------------------------------
# prefill_cmd
# ---------------------------------------------------------------------------

def prefill_cmd(
    domain: str,
    project_root: Path,
) -> None:
    """Seed wiki/foundations/ with domain background knowledge from the catalog."""
    safe_write.clear_audit()

    # Load skill spec
    try:
        _skill_spec = skill_loader.load("prefill")
    except FileNotFoundError:
        _skill_spec = "# /prefill\nSeed foundational background into wiki/foundations/."

    # Locate foundations-catalog.yaml (check both gowiki and autosci locations)
    catalog_candidates = [
        project_root / "skills" / "prefill" / "foundations-catalog.yaml",
        project_root / ".claude" / "skills" / "prefill" / "foundations-catalog.yaml",
        project_root.parent / "autosci_src" / ".claude" / "skills" / "prefill" / "foundations-catalog.yaml",
    ]
    catalog_path: Path | None = None
    for candidate in catalog_candidates:
        if candidate.exists():
            catalog_path = candidate
            break

    if catalog_path is None:
        console.print("[yellow]foundations-catalog.yaml not found; using empty catalog.[/yellow]")
        catalog: dict[str, Any] = {}
    else:
        try:
            catalog = yaml.safe_load(catalog_path.read_text(encoding="utf-8")) or {}
        except yaml.YAMLError as exc:
            console.print(f"[red]Failed to parse foundations catalog: {exc}[/red]")
            catalog = {}

    # Collect seeds for the domain + general
    domains = catalog.get("domains", {})
    seeds: list[dict] = list(domains.get("general", []))
    if domain != "general":
        seeds.extend(domains.get(domain, []))

    if not seeds:
        console.print(f"[yellow]No seeds found for domain '{domain}'. Available: {list(domains.keys())}[/yellow]")
        return

    foundations_dir = _wiki_root(project_root) / "foundations"
    foundations_dir.mkdir(parents=True, exist_ok=True)
    existing_slugs = {p.stem for p in foundations_dir.glob("*.md")}

    console.print(f"[cyan]Prefilling {len(seeds)} foundation concepts for domain '{domain}'...[/cyan]")
    created: list[str] = []

    for seed in seeds:
        slug = seed.get("slug", "")
        title = seed.get("title", "")
        summary = seed.get("summary", "")

        if not slug or not title:
            continue

        if slug in existing_slugs:
            console.print(f"[dim]Skip (exists):[/dim] {slug}")
            continue

        # Call LLM to generate page content
        messages = prompt_assembler.build_messages(
            "prefill",
            (
                f"Generate a wiki foundations page for the concept: {title!r}\n\n"
                f"Summary hint: {summary}\n"
                f"Domain: {domain}\n\n"
                f"Return JSON with keys:\n"
                f"  'frontmatter': {{title, slug, domain, status, aliases, first_introduced, summary}}\n"
                f"  'body': str (markdown body with sections: Definition, History, Variants/Types, "
                f"          Applications, Limitations, Key Papers)\n"
            ),
            extra_context=f"This is a terminal foundation page. No reverse links needed.",
        )

        try:
            raw_response = llm_adapter.chat(messages, json_mode=True)
            result = llm_adapter.extract_json(raw_response)
        except Exception as exc:
            console.print(f"[yellow]LLM failed for '{slug}': {exc}. Using stub.[/yellow]")
            result = {}

        if isinstance(result, dict):
            fm = result.get("frontmatter", {})
            body = result.get("body", f"## Definition\n\n{summary}\n")
        else:
            fm = {}
            body = f"## Definition\n\n{summary}\n"

        fm.setdefault("title", title)
        fm.setdefault("slug", slug)
        fm.setdefault("domain", domain)
        fm.setdefault("aliases", [])
        fm.setdefault("summary", summary)
        # Normalise status: schema allows only 'mainstream' | 'historical'
        _FOUNDATION_VALID_STATUS = {"mainstream", "historical"}
        _FOUNDATION_STATUS_MAP = {
            "stable": "mainstream", "established": "mainstream",
            "active": "mainstream", "foundational": "mainstream",
            "standard": "mainstream", "mature": "mainstream",
            "emerging": "mainstream", "modern": "mainstream",
            "deprecated": "historical", "legacy": "historical",
            "obsolete": "historical", "superseded": "historical",
        }
        raw_status = str(fm.get("status", "mainstream"))
        fm["status"] = _FOUNDATION_STATUS_MAP.get(raw_status, "mainstream") \
            if raw_status not in _FOUNDATION_VALID_STATUS else raw_status

        page_path = foundations_dir / f"{slug}.md"
        rec = safe_write.write_page(
            page_path,
            _build_page_content(fm, body),
            project_root=project_root,
            dry_run=False,
            overwrite=False,
        )
        console.print(f"  [{rec.action}] {rec.path}")
        if rec.action == "create":
            created.append(slug)
            existing_slugs.add(slug)

    n = len(created)
    console.print(f"\n[bold green]Created {n} foundation page(s).[/bold green]")
    if n > 0:
        _rebuild_index(project_root)
        _log(project_root, f"prefill | domain={domain} | created {n} foundations: {', '.join(created)}")


# ---------------------------------------------------------------------------
# edit_cmd
# ---------------------------------------------------------------------------

def edit_cmd(
    description: str,
    project_root: Path,
    plan_only: bool = False,
    dry_run: bool = False,
) -> None:
    """LLM-driven wiki edit using the plan/apply pattern."""
    safe_write.clear_audit()
    wiki_root = _wiki_root(project_root)

    # Step 1: Load skill 'edit'
    try:
        _edit_skill = skill_loader.load("edit")
    except FileNotFoundError:
        _edit_skill = "# /edit\nApply user-requested changes to the wiki."

    # Step 2: Build context - index.md + relevant pages
    index_path = wiki_root / "index.md"
    index_text = index_path.read_text(encoding="utf-8") if index_path.exists() else ""

    # Find pages relevant to the description
    query_keywords = _tokenize_query(description)
    relevant_pages: list[tuple[int, str, Path]] = []
    for entity_dir in ["papers", "concepts", "topics", "methods", "foundations", "ideas"]:
        dir_path = wiki_root / entity_dir
        if not dir_path.exists():
            continue
        for page_path in dir_path.glob("*.md"):
            try:
                fm, body = _read_wiki_page(page_path)
                combined = (
                    (fm.get("title", "") or "").lower() + " "
                    + " ".join(fm.get("tags", []) or []).lower() + " "
                    + page_path.stem.replace("-", " ") + " "
                    + body[:300].lower()
                )
                score = sum(1 for kw in query_keywords if kw in combined)
                if score > 0:
                    relevant_pages.append((score, page_path.stem, page_path))
            except OSError:
                pass

    relevant_pages.sort(key=lambda x: -x[0])
    top_pages = relevant_pages[:8]

    context_parts = [f"## Current wiki/index.md\n{index_text[:2000]}"]
    for _, slug, path in top_pages:
        try:
            context_parts.append(f"## wiki/.../{slug}.md\n{path.read_text(encoding='utf-8')[:1500]}")
        except OSError:
            pass
    full_context = "\n\n---\n\n".join(context_parts)

    # Step 3: Call LLM with json_mode=True to produce an EditPlan
    messages = prompt_assembler.build_messages(
        "edit",
        (
            f"Produce a wiki edit plan for the following request:\n\n{description}\n\n"
            f"Return JSON with the schema:\n"
            f"{{\n"
            f'  "description": "brief plan summary",\n'
            f'  "impacted": ["wiki/papers/foo.md", ...],\n'
            f'  "plan": [\n'
            f'    {{\n'
            f'      "kind": "create_page" | "update_frontmatter" | "append_section" | "add_edge",\n'
            f'      "target": "wiki/relative/path.md",\n'
            f'      "content": "full page content or section text",\n'
            f'      "field": "frontmatter field name (for update_frontmatter)",\n'
            f'      "value": "new value (for update_frontmatter)",\n'
            f'      "reason": "why this step is needed"\n'
            f'    }}\n'
            f'  ]\n'
            f"}}"
        ),
        extra_context=full_context,
    )

    console.print("[cyan]Generating edit plan...[/cyan]")
    try:
        raw_response = llm_adapter.chat(messages, json_mode=True)
        llm_result = llm_adapter.extract_json(raw_response)
    except Exception as exc:
        console.print(f"[red]LLM error: {exc}[/red]")
        return

    if not isinstance(llm_result, dict):
        console.print("[red]Unexpected LLM response format (expected dict).[/red]")
        return

    # Step 4: Parse into EditPlan
    try:
        plan = EditPlan.from_llm_response("edit", llm_result)
    except Exception as exc:
        console.print(f"[red]Failed to parse EditPlan: {exc}[/red]")
        return

    # Step 5: Show preview
    console.print(Panel(plan_preview(plan), title="[bold]Edit Plan Preview[/bold]", border_style="cyan"))

    # Step 6: If plan_only, stop here
    if plan_only:
        console.print("[dim]--plan-only: stopping before apply.[/dim]")
        return

    # Step 7: Confirm with user
    if not dry_run:
        try:
            confirmed = typer.confirm("Apply this plan?", default=False)
        except Exception:
            confirmed = False
        if not confirmed:
            console.print("[yellow]Edit cancelled.[/yellow]")
            return

    # Step 8: Apply
    console.print("[cyan]Applying edit plan...[/cyan]")
    records = plan_apply_apply(
        plan,
        project_root=project_root,
        wiki_root=wiki_root,
        dry_run=dry_run,
    )

    # Print audit trail
    console.print("\n[bold]Audit trail:[/bold]")
    for rec in records:
        color = "green" if rec.action == "create" else "yellow" if rec.action == "update" else "dim"
        console.print(f"  [{color}]{rec.action}[/{color}] {rec.path}")
        if rec.reason:
            console.print(f"    [dim]{rec.reason}[/dim]")

    n_changed = sum(1 for r in records if r.action not in {"skip"})
    verb = "dry-run applied" if dry_run else "applied"
    console.print(f"\n[bold green]Edit plan {verb}: {n_changed} file(s) changed.[/bold green]")

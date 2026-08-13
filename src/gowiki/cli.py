"""gowiki CLI entry-point.

Registers all Phase 0 and Phase 1 commands under a single Typer application.
The entry-point is declared in pyproject.toml as:

    [project.scripts]
    gowiki = "gowiki.cli:app"

Phase 0 commands are fully implemented in commands/phase0.py.
Phase 1 commands are loaded lazily from their respective modules; until those
modules exist, the stubs below print a helpful message and exit.

Usage examples
--------------
    gowiki setup                    # interactive .env configuration
    gowiki doctor                   # environment health check + LLM ping
    gowiki bootstrap                # create wiki/ and raw/ directory trees
    gowiki check-env                # show env-var status (no LLM call)
    gowiki prefill "machine learning"
    gowiki init "transformers"
    gowiki ingest papers/2401.00001.pdf
    gowiki discover --query "attention mechanisms" --limit 20
    gowiki ask "What is the key insight of paper X?"
    gowiki edit --plan
    gowiki check --fix
    gowiki rebuild-index
    gowiki version
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from typing import List, Optional

import typer
from rich.console import Console

# ---- Lazy import guard for phase0 so the CLI itself remains importable
# even when optional dependencies (openai, etc.) are not yet installed.
try:
    from gowiki.commands.phase0 import (
        bootstrap_cmd,
        check_env_cmd,
        doctor_cmd,
        setup_cmd,
    )
    _PHASE0_AVAILABLE = True
except ImportError as _phase0_err:  # pragma: no cover
    _PHASE0_AVAILABLE = False
    _PHASE0_ERR = _phase0_err

# ---------------------------------------------------------------------------
# App
# ---------------------------------------------------------------------------

app = typer.Typer(
    name="gowiki",
    help="Phase 0/1 knowledge wiki agent powered by Gemini Flash",
    no_args_is_help=True,
    rich_markup_mode="rich",
    context_settings={"help_option_names": ["-h", "--help"]},
)

console = Console()

# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------

_PROJECT_ROOT_OPTION = typer.Option(
    None,
    "--project-root",
    "-r",
    help="Project root directory. Auto-detected when omitted.",
    show_default=False,
)

_QUIET_OPTION = typer.Option(
    False,
    "--quiet",
    "-q",
    help="Suppress startup banner and non-essential output.",
)


def _project_root(override: Optional[Path] = None) -> Path:
    """Return the project root directory.

    Search strategy (first match wins):
    1. *override* argument when explicitly provided by the user.
    2. Walk upward from cwd looking for ``pyproject.toml``.
    3. Walk upward from cwd looking for a ``wiki/`` subdirectory.
    4. Fall back to cwd.
    """
    if override is not None:
        return override.resolve()

    cwd = Path.cwd().resolve()
    for candidate in [cwd, *cwd.parents]:
        if (candidate / "pyproject.toml").exists():
            return candidate
        if (candidate / "wiki").is_dir():
            return candidate

    return cwd


def _load_env(project_root: Path) -> None:
    """Ensure .env is loaded into os.environ (idempotent).

    Tries the package-internal loader first; falls back to a manual
    mini-parser so the CLI works even before `pip install -e .`.
    """
    import os

    tools_dir = project_root / "src" / "gowiki" / "tools"
    if tools_dir.exists() and str(tools_dir) not in sys.path:
        sys.path.insert(0, str(tools_dir))
    try:
        import _env  # noqa: F401
        return
    except ImportError:
        pass

    env_path = project_root / ".env"
    if not env_path.exists():
        return
    for line in env_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip()
        if key and key not in os.environ:
            os.environ[key] = value


def _banner(quiet: bool = False) -> None:
    """Print a startup banner unless --quiet is set."""
    if quiet:
        return
    from gowiki import __version__  # local import keeps startup fast

    console.print(
        f"[bold cyan]gowiki[/bold cyan] [dim]v{__version__}[/dim]"
        " — knowledge wiki agent",
        highlight=False,
    )


def _phase1_stub(name: str) -> None:
    """Print a Phase 1 loading message (used by all stub commands)."""
    console.print(f"[bold yellow]Phase 1:[/bold yellow] {name} — loading skill…")
    console.print(
        "[dim]This command is not yet implemented. "
        "Implement gowiki/commands/phase1.py to activate it.[/dim]"
    )
    raise typer.Exit(code=1)


# ---------------------------------------------------------------------------
# Phase 0 commands
# ---------------------------------------------------------------------------

@app.command("setup")
def setup(
    force: bool = typer.Option(
        False,
        "--force",
        "-f",
        help="Overwrite existing non-empty .env values.",
    ),
    quiet: bool = _QUIET_OPTION,
    project_root_opt: Optional[Path] = _PROJECT_ROOT_OPTION,
) -> None:
    """Interactive first-time .env configuration.

    Copies .env.example → .env when the file does not exist, then prompts
    for LLM_BASE_URL, LLM_API_KEY, and LLM_MODEL.  Existing non-empty
    values are preserved unless [bold]--force[/bold] is given.
    """
    root = _project_root(project_root_opt)
    _banner(quiet)
    _load_env(root)
    if not _PHASE0_AVAILABLE:
        console.print(f"[red]Cannot load phase0 commands: {_PHASE0_ERR}[/red]")
        raise typer.Exit(code=1)
    setup_cmd(root, force=force)


@app.command("doctor")
def doctor(
    quiet: bool = _QUIET_OPTION,
    project_root_opt: Optional[Path] = _PROJECT_ROOT_OPTION,
) -> None:
    """Full environment health check including LLM ping.

    Verifies that all required environment variables are set, that schema and
    template files exist, that wiki/ subdirectories are present, and that the
    configured LLM endpoint responds correctly.

    Exits with code [bold]1[/bold] if any critical check fails.
    """
    root = _project_root(project_root_opt)
    _banner(quiet)
    _load_env(root)
    if not _PHASE0_AVAILABLE:
        console.print(f"[red]Cannot load phase0 commands: {_PHASE0_ERR}[/red]")
        raise typer.Exit(code=1)
    doctor_cmd(root)


@app.command("bootstrap")
def bootstrap(
    quiet: bool = _QUIET_OPTION,
    project_root_opt: Optional[Path] = _PROJECT_ROOT_OPTION,
) -> None:
    """Create wiki/ and raw/ directory trees.

    Idempotent — safe to run on an already-initialised project.
    Creates wiki/{papers,concepts,topics,methods,people,foundations,Summary,graph,ideas}/
    and raw/{papers,notes,web,discovered,tmp}/ plus wiki/index.md and wiki/log.md.
    """
    root = _project_root(project_root_opt)
    _banner(quiet)
    if not _PHASE0_AVAILABLE:
        console.print(f"[red]Cannot load phase0 commands: {_PHASE0_ERR}[/red]")
        raise typer.Exit(code=1)
    bootstrap_cmd(root)


@app.command("check-env")
def check_env(
    quiet: bool = _QUIET_OPTION,
    project_root_opt: Optional[Path] = _PROJECT_ROOT_OPTION,
) -> None:
    """Quick environment variable status (no LLM call).

    Reads .env, shows which variables are set or unset, and displays Python
    version / virtual-env information.
    """
    root = _project_root(project_root_opt)
    _banner(quiet)
    _load_env(root)
    if not _PHASE0_AVAILABLE:
        console.print(f"[red]Cannot load phase0 commands: {_PHASE0_ERR}[/red]")
        raise typer.Exit(code=1)
    check_env_cmd(root)


# ---------------------------------------------------------------------------
# Phase 1 commands — stubs
# ---------------------------------------------------------------------------

@app.command("prefill")
def prefill(
    domain: str = typer.Argument(..., help="Research domain or topic to pre-fill."),
    quiet: bool = _QUIET_OPTION,
    project_root_opt: Optional[Path] = _PROJECT_ROOT_OPTION,
) -> None:
    """[Phase 1] Pre-fill the wiki with foundational papers for a domain.

    Runs arXiv search + Semantic Scholar expansion to bootstrap the wiki
    with high-quality seed papers for [bold]DOMAIN[/bold].
    """
    root = _project_root(project_root_opt)
    _banner(quiet)
    _load_env(root)

    try:
        from gowiki.commands.phase1 import prefill_cmd  # type: ignore

        prefill_cmd(domain=domain, project_root=root)
    except ImportError:
        _phase1_stub(f"prefill {domain!r}")


@app.command("init")
def init_topic(
    topic: str = typer.Argument(..., help="Topic slug or title to initialise."),
    quiet: bool = _QUIET_OPTION,
    project_root_opt: Optional[Path] = _PROJECT_ROOT_OPTION,
) -> None:
    """[Phase 1] Initialise a new topic entity in the wiki.

    Creates a wiki/topics/<slug>.md stub from the template and opens it for
    editing if $EDITOR is set.
    """
    root = _project_root(project_root_opt)
    _banner(quiet)
    _load_env(root)

    try:
        from gowiki.commands.phase1 import init_cmd  # type: ignore

        init_cmd(topic=topic, project_root=root)
    except ImportError:
        _phase1_stub(f"init {topic!r}")


@app.command("ingest")
def ingest(
    sources: List[str] = typer.Argument(
        ..., help="File paths or arXiv IDs to ingest."
    ),
    quiet: bool = _QUIET_OPTION,
    project_root_opt: Optional[Path] = _PROJECT_ROOT_OPTION,
) -> None:
    """[Phase 1] Ingest one or more papers / notes into the wiki.

    Accepts local PDF paths, arXiv IDs (e.g. 2401.00001), or URLs.
    Extracts metadata, runs LLM summarisation, and writes a wiki/papers/ entry.
    """
    root = _project_root(project_root_opt)
    _banner(quiet)
    _load_env(root)

    try:
        from gowiki.commands.phase1 import ingest_cmd  # type: ignore

        ingest_cmd(sources=sources, project_root=root)
    except ImportError:
        _phase1_stub(f"ingest {sources!r}")


@app.command("discover")
def discover(
    query: str = typer.Option(..., "--query", "-q", help="Natural-language search query."),
    limit: int = typer.Option(10, "--limit", "-n", help="Maximum number of results."),
    quiet: bool = _QUIET_OPTION,
    project_root_opt: Optional[Path] = _PROJECT_ROOT_OPTION,
) -> None:
    """[Phase 1] Discover new papers related to a query.

    Searches arXiv and Semantic Scholar for papers matching [bold]QUERY[/bold]
    and adds them to the raw/discovered/ staging area for review.
    """
    root = _project_root(project_root_opt)
    _banner(quiet)
    _load_env(root)

    try:
        from gowiki.commands.phase1 import discover_cmd  # type: ignore

        discover_cmd(query=query, limit=limit, project_root=root)
    except ImportError:
        _phase1_stub(f"discover --query {query!r} --limit {limit}")


@app.command("ask")
def ask(
    query: str = typer.Argument(..., help="Question to answer using the wiki."),
    quiet: bool = _QUIET_OPTION,
    project_root_opt: Optional[Path] = _PROJECT_ROOT_OPTION,
) -> None:
    """[Phase 1] Answer a question using wiki knowledge.

    Compiles relevant context from the wiki graph and sends it to the LLM
    for a grounded, citation-aware answer.
    """
    root = _project_root(project_root_opt)
    _banner(quiet)
    _load_env(root)

    try:
        from gowiki.commands.phase1 import ask_cmd  # type: ignore

        ask_cmd(query=query, project_root=root)
    except ImportError:
        _phase1_stub(f"ask {query!r}")


@app.command("ideate")
def ideate(
    topic: str = typer.Argument(..., help="Research topic to generate ideas for."),
    limit: int = typer.Option(5, "--limit", "-n", help="Maximum number of ideas to generate."),
    dry_run: bool = typer.Option(False, "--dry-run", help="Preview without writing files."),
    verbose: bool = typer.Option(False, "--verbose", "-v", help="Show matched pages and edges."),
    quiet: bool = _QUIET_OPTION,
    project_root_opt: Optional[Path] = _PROJECT_ROOT_OPTION,
) -> None:
    """[Phase 1] Generate research ideas grounded in the wiki.

    Analyses ingested papers, concepts, and graph edges to propose
    novel research directions, gaps to fill, or method combinations.
    Saves each idea to wiki/ideas/{slug}.md.

    \b
    Examples:
      gowiki ideate "process mining"
      gowiki ideate "conformance checking" --limit 3
      gowiki ideate "event knowledge graph" --dry-run --verbose
    """
    root = _project_root(project_root_opt)
    _banner(quiet)
    _load_env(root)

    try:
        from gowiki.commands.phase1 import ideate_cmd  # type: ignore

        ideate_cmd(
            topic=topic,
            project_root=root,
            limit=limit,
            dry_run=dry_run,
            verbose=verbose,
        )
    except ImportError:
        _phase1_stub(f"ideate {topic!r}")
        

@app.command("edit")
def edit(
    description: str = typer.Argument("", help="What to edit / what changes to make."),
    plan: bool = typer.Option(False, "--plan", help="Generate an edit plan only."),
    dry_run: bool = typer.Option(False, "--dry-run", help="Show plan but do not write anything."),
    quiet: bool = _QUIET_OPTION,
    project_root_opt: Optional[Path] = _PROJECT_ROOT_OPTION,
) -> None:
    """[Phase 1] Generate or apply wiki edits via the plan/apply pattern.

    Examples:
      gowiki edit "add importance scores to all RAG papers" --plan
      gowiki edit "link self-rag to dense-passage-retrieval" --dry-run
      gowiki edit "update tldr for rag-for-knowledge-intensive-nlp"
    """
    root = _project_root(project_root_opt)
    _banner(quiet)
    _load_env(root)

    if not description:
        console.print("[red]Укажи описание что нужно отредактировать. Пример:[/red]")
        console.print('  gowiki edit "add importance scores to all RAG papers" --plan')
        raise typer.Exit(code=1)

    try:
        from gowiki.commands.phase1 import edit_cmd  # type: ignore

        edit_cmd(description=description, project_root=root, plan_only=plan, dry_run=dry_run)
    except ImportError:
        _phase1_stub(f"edit {description!r}")


@app.command("check")
def check(
    fix: bool = typer.Option(False, "--fix", help="Auto-fix deterministic issues."),
    json_output: bool = typer.Option(False, "--json", help="Output results as JSON."),
    quiet: bool = _QUIET_OPTION,
    project_root_opt: Optional[Path] = _PROJECT_ROOT_OPTION,
) -> None:
    """[Phase 1] Lint and validate the wiki.

    Checks for broken wikilinks, missing frontmatter fields, orphan pages,
    schema violations, and graph inconsistencies.  Pass [bold]--fix[/bold] to
    automatically repair deterministic issues.
    """
    root = _project_root(project_root_opt)
    _banner(quiet)
    _load_env(root)

    # If the tools/lint.py runner is available, call it directly.
    lint_script = root / "src" / "gowiki" / "tools" / "lint.py"
    if not lint_script.exists():
        lint_script = root / "tools" / "lint.py"

    if lint_script.exists():
        cmd = [sys.executable, str(lint_script)]
        wiki_dir = root / "wiki"
        if wiki_dir.exists():
            cmd += ["--wiki-dir", str(wiki_dir)]
        if fix:
            cmd.append("--fix")
        if json_output:
            cmd.append("--json")
        result = subprocess.run(cmd)
        raise typer.Exit(code=result.returncode)

    try:
        from gowiki.commands.phase1 import check_cmd  # type: ignore

        check_cmd(fix=fix, json_output=json_output, project_root=root)
    except ImportError:
        _phase1_stub("check")


# ---------------------------------------------------------------------------
# Utility commands
# ---------------------------------------------------------------------------

@app.command("rebuild-index")
def rebuild_index(
    quiet: bool = _QUIET_OPTION,
    project_root_opt: Optional[Path] = _PROJECT_ROOT_OPTION,
) -> None:
    """Rebuild wiki/index.md from the current wiki contents.

    Delegates to ``tools/research_wiki.py rebuild-index wiki/``.
    """
    root = _project_root(project_root_opt)
    _banner(quiet)
    _load_env(root)

    # Locate research_wiki.py — support both installed and editable layouts.
    candidates = [
        root / "src" / "gowiki" / "tools" / "research_wiki.py",
        root / "tools" / "research_wiki.py",
    ]
    script: Optional[Path] = None
    for c in candidates:
        if c.exists():
            script = c
            break

    if script is None:
        console.print(
            "[red]Cannot find research_wiki.py.[/red] "
            "Expected at src/gowiki/tools/research_wiki.py or tools/research_wiki.py."
        )
        raise typer.Exit(code=1)

    wiki_dir = root / "wiki"
    cmd = [sys.executable, str(script), "rebuild-index", str(wiki_dir)]
    if not quiet:
        console.print(f"[dim]Running:[/dim] {' '.join(cmd)}")
    result = subprocess.run(cmd)
    raise typer.Exit(code=result.returncode)


@app.command("fix-wiki")
def fix_wiki(
    quiet: bool = _QUIET_OPTION,
    project_root_opt: Optional[Path] = _PROJECT_ROOT_OPTION,
) -> None:
    """Fix common schema violations in existing wiki pages.

    Repairs in-place (creates .bak backups):

    \b
    - foundations/*.md: normalises status to 'mainstream'|'historical'
    - papers/*.md:      adds missing tags/importance/date_added/tldr defaults
    """
    import re
    import yaml as _yaml

    root = _project_root(project_root_opt)
    _banner(quiet)
    wiki_root = root / "wiki"

    _FOUNDATION_STATUS_MAP = {
        "stable": "mainstream", "established": "mainstream",
        "active": "mainstream", "foundational": "mainstream",
        "standard": "mainstream", "mature": "mainstream",
        "emerging": "mainstream", "modern": "mainstream",
        "deprecated": "historical", "legacy": "historical",
        "obsolete": "historical", "superseded": "historical",
    }
    _VALID_STATUS = {"mainstream", "historical"}

    fixed = 0

    # ---- Fix foundations/*.md status ----------------------------------------
    foundations_dir = wiki_root / "foundations"
    if foundations_dir.exists():
        for md in sorted(foundations_dir.glob("*.md")):
            text = md.read_text(encoding="utf-8")
            fm_match = re.match(r"^---\s*\n(.*?)\n---\s*\n", text, re.DOTALL)
            if not fm_match:
                continue
            try:
                fm = _yaml.safe_load(fm_match.group(1)) or {}
            except _yaml.YAMLError:
                continue
            raw = str(fm.get("status", "mainstream"))
            if raw in _VALID_STATUS:
                continue
            new_status = _FOUNDATION_STATUS_MAP.get(raw, "mainstream")
            fm["status"] = new_status
            import shutil
            shutil.copy2(md, md.with_suffix(".md.bak"))
            fm_str = _yaml.dump(fm, allow_unicode=True, default_flow_style=False).strip()
            body = text[fm_match.end():]
            md.write_text(f"---\n{fm_str}\n---\n\n{body.lstrip()}", encoding="utf-8")
            console.print(f"  [green]fixed[/green] {md.name}: status {raw!r} → {new_status!r}")
            fixed += 1

    # ---- Fix papers/*.md missing tags/importance ----------------------------
    from datetime import date as _date
    papers_dir = wiki_root / "papers"
    if papers_dir.exists():
        for md in sorted(papers_dir.glob("*.md")):
            text = md.read_text(encoding="utf-8")
            fm_match = re.match(r"^---\s*\n(.*?)\n---\s*\n", text, re.DOTALL)
            if not fm_match:
                continue
            try:
                fm = _yaml.safe_load(fm_match.group(1)) or {}
            except _yaml.YAMLError:
                continue
            changed = False
            if "tags" not in fm:
                fm["tags"] = []
                changed = True
            if "importance" not in fm:
                fm["importance"] = 3
                changed = True
            if "date_added" not in fm:
                fm["date_added"] = _date.today().isoformat()
                changed = True
            if not changed:
                continue
            import shutil
            shutil.copy2(md, md.with_suffix(".md.bak"))
            fm_str = _yaml.dump(fm, allow_unicode=True, default_flow_style=False).strip()
            body = text[fm_match.end():]
            md.write_text(f"---\n{fm_str}\n---\n\n{body.lstrip()}", encoding="utf-8")
            console.print(f"  [green]fixed[/green] {md.name}: added missing fields")
            fixed += 1

    console.print(f"\n[bold green]Fixed {fixed} page(s).[/bold green]")
    if fixed > 0:
        console.print("[dim]Backups saved as .md.bak[/dim]")

        
@app.command("version")
def version() -> None:
    """Print the installed gowiki version."""
    try:
        from gowiki import __version__
    except ImportError:
        __version__ = "unknown"

    try:
        from importlib.metadata import version as pkg_version

        dist_version = pkg_version("gowiki")
    except Exception:  # noqa: BLE001
        dist_version = __version__

    console.print(f"gowiki {dist_version}")


# ---------------------------------------------------------------------------
# Entry-point guard
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    app()

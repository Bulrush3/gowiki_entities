"""Phase 0 CLI command implementations for gowiki.

Provides four commands that together constitute the project bootstrap/health
layer:

    doctor_cmd    — full environment health check, including an LLM ping
    setup_cmd     — interactive first-time .env configuration
    bootstrap_cmd — create the canonical wiki/ and raw/ directory trees
    check_env_cmd — fast environment variable dump (no LLM call)

All functions accept a *project_root* argument so they can be exercised in
tests against a temporary directory.
"""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path
from typing import Optional

import typer
from rich.console import Console
from rich.table import Table
from rich import box

console = Console()

# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _load_env(project_root: Path) -> None:
    """Load .env from project_root (and ~/. env) into os.environ."""
    # Prefer the package-internal loader when available.
    tools_dir = project_root / "src" / "gowiki" / "tools"
    if tools_dir.exists() and str(tools_dir) not in sys.path:
        sys.path.insert(0, str(tools_dir))
    try:
        import _env  # noqa: F401  (side-effect import)
    except ImportError:
        # Fallback: manual mini-parser for the project .env only.
        env_path = project_root / ".env"
        if env_path.exists():
            for line in env_path.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, _, value = line.partition("=")
                key = key.strip()
                value = value.strip()
                if key and key not in os.environ:
                    os.environ[key] = value


def _entity_dirs(project_root: Path) -> list[str]:
    """Список директорий сущностей — из runtime/schema/entities.yaml.

    Раньше он был продублирован здесь константой, из-за чего при смене
    сущностной модели bootstrap продолжал создавать старые папки.
    """
    # Схема лежит в runtime/ рядом с пакетом, а не внутри проекта пользователя,
    # поэтому путь считаем от файла — как это делает research_wiki.py.
    candidates = [Path(__file__).resolve().parents[3], project_root]
    for candidate in candidates:
        if str(candidate) not in sys.path:
            sys.path.insert(0, str(candidate))
    try:
        from runtime.loader import ENTITY_DIRS
    except Exception:  # noqa: BLE001 — схему проверяет отдельный чек в doctor
        return []
    return list(ENTITY_DIRS)


def _status_cell(ok: bool, ok_text: str = "OK", fail_text: str = "MISSING") -> str:
    """Return a Rich-formatted status string."""
    if ok:
        return f"[bold green]{ok_text}[/bold green]"
    return f"[bold red]{fail_text}[/bold red]"


def _check_icon(ok: bool) -> str:
    return "[green]✔[/green]" if ok else "[red]✘[/red]"


# ---------------------------------------------------------------------------
# doctor_cmd
# ---------------------------------------------------------------------------

def doctor_cmd(project_root: Path) -> None:  # noqa: C901
    """Check environment health, file presence, and LLM reachability.

    Exits with code 1 if any *critical* check fails.
    """
    _load_env(project_root)

    table = Table(
        title="[bold]gowiki doctor[/bold]",
        box=box.ROUNDED,
        show_header=True,
        header_style="bold cyan",
    )
    table.add_column("Check", style="dim", min_width=38)
    table.add_column("Status", min_width=10)
    table.add_column("Detail", min_width=30)

    failures: list[str] = []

    # ---- 1. Environment variables -----------------------------------------
    env_vars = {
        "LLM_BASE_URL": (True, "LLM endpoint"),
        "CLOUD_LLM_ACCESS_KEY": (True, "Cloud.ru IAM token"),
        "LLM_MODEL":    (True, "LLM model name"),
    }
    for var, (critical, label) in env_vars.items():
        value = os.environ.get(var, "")
        ok = bool(value)
        if not ok and critical:
            failures.append(var)
        display = value[:40] + "…" if len(value) > 40 else value
        if var == "CLOUD_LLM_ACCESS_KEY" and value:
            display = value[:4] + "****"
        table.add_row(
            f"Env: {var}",
            _status_cell(ok),
            display if ok else f"[red]not set[/red]",
        )

    # ---- 2. runtime/schema/*.yaml -----------------------------------------
    schema_dir = project_root / "runtime" / "schema"
    schema_files = list(schema_dir.glob("*.yaml")) if schema_dir.exists() else []
    schema_ok = len(schema_files) > 0
    if not schema_ok:
        failures.append("runtime/schema/*.yaml")
    table.add_row(
        "Files: runtime/schema/*.yaml",
        _status_cell(schema_ok),
        f"{len(schema_files)} file(s) found" if schema_ok else str(schema_dir),
    )

    # ---- 3. runtime/templates/*.md.tmpl -----------------------------------
    tmpl_dir = project_root / "runtime" / "templates"
    tmpl_files = list(tmpl_dir.glob("*.md.tmpl")) if tmpl_dir.exists() else []
    tmpl_ok = len(tmpl_files) > 0
    if not tmpl_ok:
        failures.append("runtime/templates/*.md.tmpl")
    table.add_row(
        "Files: runtime/templates/*.md.tmpl",
        _status_cell(tmpl_ok),
        f"{len(tmpl_files)} template(s) found" if tmpl_ok else str(tmpl_dir),
    )

    # ---- 4. wiki/ subdirectories ------------------------------------------
    wiki_subdirs = _entity_dirs(project_root) + ["graph"]
    wiki_root = project_root / "wiki"
    missing_wiki = [d for d in wiki_subdirs if not (wiki_root / d).exists()]
    wiki_ok = len(missing_wiki) == 0
    table.add_row(
        "Dirs: wiki/ subdirectories",
        _status_cell(wiki_ok),
        (
            f"all {len(wiki_subdirs)} present"
            if wiki_ok
            else f"missing: {', '.join(missing_wiki)}"
        ),
    )

    # ---- 5. LLM ping (через adapter.ping() — LangChain ChatOpenAI) ----------
    llm_ok = False
    llm_detail = "skipped (CLOUD_LLM_ACCESS_KEY не задан)"
    if os.environ.get("LLM_BASE_URL") and os.environ.get("CLOUD_LLM_ACCESS_KEY"):
        try:
            from gowiki.llm.adapter import ping as _llm_ping, _get_model
            model = _get_model()
            llm_ok = _llm_ping()
            llm_detail = f'model={model!r} — {"PASS" if llm_ok else "нет ответа OK"}'
            if not llm_ok:
                failures.append("LLM ping")
        except Exception as exc:  # noqa: BLE001
            llm_detail = f"[red]{type(exc).__name__}: {exc}[/red]"
            failures.append("LLM ping")
    if not llm_ok and "LLM ping" not in failures:
        if not os.environ.get("LLM_BASE_URL") or not os.environ.get("CLOUD_LLM_ACCESS_KEY"):
            pass  # skipped — не ошибка, просто переменные не заданы
        else:
            failures.append("LLM ping")

    table.add_row(
        "LLM: ping (Reply with: OK)",
        _status_cell(llm_ok, ok_text="PASS", fail_text="FAIL"),
        llm_detail,
    )

    console.print()
    console.print(table)
    console.print()

    if failures:
        console.print(
            f"[bold red]✘ {len(failures)} critical check(s) failed:[/bold red] "
            + ", ".join(failures)
        )
        raise typer.Exit(code=1)
    else:
        console.print("[bold green]✔ All checks passed.[/bold green]")


# ---------------------------------------------------------------------------
# setup_cmd
# ---------------------------------------------------------------------------

def setup_cmd(project_root: Path, force: bool = False) -> None:
    """Interactive first-time .env configuration.

    Copies .env.example → .env when the file does not yet exist, then
    prompts for LLM_BASE_URL, LLM_API_KEY, and LLM_MODEL.  Existing
    non-empty values are preserved unless *force* is True.
    """
    env_path = project_root / ".env"
    example_path = project_root / ".env.example"

    # --- Create .env from example if needed --------------------------------
    if not env_path.exists():
        if example_path.exists():
            shutil.copy(example_path, env_path)
            console.print(f"[green]Created[/green] [bold]{env_path}[/bold] from .env.example")
        else:
            env_path.write_text(
                "# gowiki environment — created by `gowiki setup`\n"
                "LLM_BASE_URL=\nLLM_API_KEY=\nLLM_MODEL=google/gemini-3-flash-preview\n",
                encoding="utf-8",
            )
            console.print(f"[yellow]Created[/yellow] [bold]{env_path}[/bold] (no .env.example found)")
    else:
        console.print(f"[dim].env already exists:[/dim] {env_path}")

    # Load current values so we can detect what's already set
    _load_env(project_root)

    def _read_env_file_value(key: str) -> str:
        """Read the raw value of *key* from the .env file (not os.environ)."""
        if not env_path.exists():
            return ""
        for line in env_path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line.startswith("#") or "=" not in line:
                continue
            k, _, v = line.partition("=")
            if k.strip() == key:
                return v.strip()
        return ""

    def _set_env_file_value(key: str, value: str) -> None:
        """Write or update *key=value* in the .env file."""
        content = env_path.read_text(encoding="utf-8") if env_path.exists() else ""
        lines = content.splitlines(keepends=True)
        found = False
        new_lines: list[str] = []
        for line in lines:
            stripped = line.strip()
            if stripped.startswith("#") or "=" not in stripped:
                new_lines.append(line)
                continue
            k, _, _ = stripped.partition("=")
            if k.strip() == key:
                new_lines.append(f"{key}={value}\n")
                found = True
            else:
                new_lines.append(line)
        if not found:
            new_lines.append(f"{key}={value}\n")
        env_path.write_text("".join(new_lines), encoding="utf-8")

    console.print()
    console.print("[bold cyan]gowiki setup[/bold cyan] — configure LLM connection\n")

    prompts: list[tuple[str, str, str]] = [
        (
            "LLM_BASE_URL",
            "LLM base URL",
            "https://generativelanguage.googleapis.com/v1beta/openai",
        ),
        ("CLOUD_LLM_ACCESS_KEY", "Cloud.ru IAM token", ""),
        ("LLM_MODEL", "LLM model name", "google/gemini-3-flash-preview"),
    ]

    summary: list[tuple[str, str, str]] = []  # (key, old, new)

    for key, label, default in prompts:
        current = _read_env_file_value(key)
        if current and not force:
            console.print(
                f"  [dim]{key}[/dim] already set — skipping "
                f"[dim](use --force to overwrite)[/dim]"
            )
            summary.append((key, current, current))
            continue

        if key == "CLOUD_LLM_ACCESS_KEY":
            prompt_text = f"{label} (input hidden)"
            new_val = typer.prompt(prompt_text, default=current or "", hide_input=True)
        else:
            prompt_text = f"{label}"
            new_val = typer.prompt(prompt_text, default=current or default)

        if new_val and new_val != current:
            _set_env_file_value(key, new_val)
            summary.append((key, current, new_val))
        else:
            summary.append((key, current, current))

    # Print summary table
    console.print()
    tbl = Table(
        title="[bold]Setup summary[/bold]",
        box=box.SIMPLE_HEAVY,
        show_header=True,
        header_style="bold",
    )
    tbl.add_column("Variable", style="bold cyan")
    tbl.add_column("Status")
    tbl.add_column("Value")

    for key, old, new in summary:
        if not new:
            status = "[red]unset[/red]"
            display = "[dim]—[/dim]"
        elif old == new:
            status = "[dim]unchanged[/dim]"
            display = (new[:4] + "****") if key == "CLOUD_LLM_ACCESS_KEY" else new
        else:
            status = "[green]updated[/green]"
            display = (new[:4] + "****") if key == "CLOUD_LLM_ACCESS_KEY" else new

        tbl.add_row(key, status, display)

    console.print(tbl)
    console.print(f"\n[dim]Config written to:[/dim] {env_path}")


# ---------------------------------------------------------------------------
# bootstrap_cmd
# ---------------------------------------------------------------------------

def bootstrap_cmd(project_root: Path) -> None:
    """Create the canonical wiki/ and raw/ directory trees.

    Idempotent — safe to run multiple times; existing paths are left alone.
    """
    console.print("[bold cyan]gowiki bootstrap[/bold cyan] — initialising directory structure\n")

    wiki_subdirs = _entity_dirs(project_root) + ["graph"]
    if not wiki_subdirs[:-1]:
        console.print(
            "[red]Не удалось прочитать runtime/schema/entities.yaml — "
            "директории сущностей не созданы.[/red]"
        )
    raw_subdirs = ["documents", "notes", "web", "discovered", "tmp"]

    created: list[str] = []
    skipped: list[str] = []

    def _ensure(path: Path, label: str) -> None:
        if path.exists():
            skipped.append(label)
        else:
            path.mkdir(parents=True, exist_ok=True)
            created.append(label)

    # wiki/ subdirs
    wiki_root = project_root / "wiki"
    for sub in wiki_subdirs:
        _ensure(wiki_root / sub, f"wiki/{sub}/")

    # raw/ subdirs
    raw_root = project_root / "raw"
    for sub in raw_subdirs:
        _ensure(raw_root / sub, f"raw/{sub}/")

    # wiki/index.md
    index_path = wiki_root / "index.md"
    if not index_path.exists():
        entity_links = " · ".join(f"[{d}]({d}/)" for d in wiki_subdirs if d != "graph")
        index_path.write_text(
            "# Wiki Index\n\n"
            "_Auto-generated by `gowiki bootstrap`. Edit freely._\n\n"
            "## Entity types\n\n"
            f"{entity_links}\n",
            encoding="utf-8",
        )
        created.append("wiki/index.md")
    else:
        skipped.append("wiki/index.md")

    # wiki/log.md
    log_path = wiki_root / "log.md"
    if not log_path.exists():
        log_path.write_text(
            "# Activity Log\n\n"
            "_Append-only log maintained by `gowiki`. Do not edit manually._\n",
            encoding="utf-8",
        )
        created.append("wiki/log.md")
    else:
        skipped.append("wiki/log.md")

    # Report
    if created:
        console.print("[bold green]Created:[/bold green]")
        for item in created:
            console.print(f"  [green]+[/green] {item}")
    else:
        console.print("[dim]Nothing to create — all paths already exist.[/dim]")

    if skipped:
        console.print(f"\n[dim]Skipped {len(skipped)} existing path(s).[/dim]")

    console.print(
        f"\n[bold]Done.[/bold] {len(created)} created, {len(skipped)} already present."
    )


# ---------------------------------------------------------------------------
# check_env_cmd
# ---------------------------------------------------------------------------

def check_env_cmd(project_root: Path) -> None:
    """Quick environment validation — no LLM call made."""
    _load_env(project_root)

    console.print("[bold cyan]gowiki check-env[/bold cyan]\n")

    # ---- Python / venv info -----------------------------------------------
    py_version = sys.version.split()[0]
    in_venv = sys.prefix != sys.base_prefix
    venv_path = sys.prefix if in_venv else "(none)"

    info_tbl = Table(box=box.SIMPLE, show_header=False, padding=(0, 1))
    info_tbl.add_column("Key", style="dim", min_width=20)
    info_tbl.add_column("Value")
    info_tbl.add_row("Python version", py_version)
    info_tbl.add_row(
        "Virtual env",
        f"[green]active[/green] ({venv_path})" if in_venv else "[yellow]not active[/yellow]",
    )
    info_tbl.add_row(".env path", str(project_root / ".env"))
    info_tbl.add_row(
        ".env exists",
        (
            "[green]yes[/green]"
            if (project_root / ".env").exists()
            else "[red]no[/red] — run `gowiki setup`"
        ),
    )
    console.print(info_tbl)
    console.print()

    # ---- Environment variables table -------------------------------------
    env_keys: list[tuple[str, bool, str]] = [
        # (key, critical, description)
        ("LLM_BASE_URL", True, "LLM OpenAI-compat endpoint"),
        ("CLOUD_LLM_ACCESS_KEY", True, "Cloud.ru IAM token"),
        ("LLM_MODEL", True, "Model identifier"),
        ("ARXIV_CATEGORIES", False, "arXiv category filter"),
        ("SEMANTIC_SCHOLAR_API_KEY", False, "Semantic Scholar token"),
        ("WIKI_ROOT", False, "Override wiki root path"),
    ]

    env_tbl = Table(
        title="Environment variables",
        box=box.ROUNDED,
        show_header=True,
        header_style="bold cyan",
    )
    env_tbl.add_column("Variable", style="bold", min_width=28)
    env_tbl.add_column("Required", min_width=8)
    env_tbl.add_column("Status", min_width=8)
    env_tbl.add_column("Value", min_width=28)

    all_critical_ok = True
    for key, critical, desc in env_keys:
        value = os.environ.get(key, "")
        is_set = bool(value)
        if critical and not is_set:
            all_critical_ok = False

        required_str = "[bold]yes[/bold]" if critical else "[dim]no[/dim]"
        status_str = (
            "[green]set[/green]" if is_set else "[red]unset[/red]"
        )
        if key == "LLM_API_KEY" and value:
            display = value[:4] + "****"
        elif value:
            display = value[:60] + ("…" if len(value) > 60 else "")
        else:
            display = f"[dim]—[/dim]  ({desc})"

        env_tbl.add_row(key, required_str, status_str, display)

    console.print(env_tbl)
    console.print()

    if all_critical_ok:
        console.print("[bold green]✔ All required variables are set.[/bold green]")
    else:
        console.print(
            "[bold yellow]⚠ Some required variables are missing.[/bold yellow]  "
            "Run [bold]`gowiki setup`[/bold] to configure."
        )

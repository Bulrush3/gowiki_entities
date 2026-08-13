"""Tests for tools/lint.py — wiki structural checks."""
from __future__ import annotations
import sys
from pathlib import Path

# Path setup: lint.py uses runtime/ imports
sys.path.insert(0, str(Path(__file__).parent.parent))
sys.path.insert(0, str(Path(__file__).parent.parent / "src" / "gowiki" / "tools"))

import pytest

from runtime.loader import ENTITY_DIRS


@pytest.fixture
def wiki_dir(tmp_path: Path) -> Path:
    """Minimal wiki structure — directories come from the schema."""
    for d in [*ENTITY_DIRS, "graph"]:
        (tmp_path / d).mkdir()
    (tmp_path / "graph" / "edges.jsonl").write_text("")
    (tmp_path / "graph" / "citations.jsonl").write_text("")
    return tmp_path


def _write_page(wiki_dir: Path, kind: str, slug: str, content: str) -> Path:
    p = wiki_dir / kind / f"{slug}.md"
    p.write_text(content, encoding="utf-8")
    return p


def test_no_issues_on_empty_wiki(wiki_dir, tmp_path):
    """Empty wiki should have no issues."""
    from lint import lint
    issues = lint(wiki_dir)
    assert issues == []


def test_missing_required_field(wiki_dir):
    """Документ без обязательного 'title' должен дать missing-field."""
    from lint import lint
    _write_page(wiki_dir, "documents", "doc-bez-zagolovka", """---
slug: doc-bez-zagolovka
doc_kind: study_report
tags: [test]
---

## Описание
Документ без заголовка.
""")
    issues = lint(wiki_dir)
    assert "missing-field" in [i.category for i in issues]


def test_broken_wikilink(wiki_dir):
    """Ссылка на несуществующую страницу должна дать broken-link."""
    from lint import lint
    _write_page(wiki_dir, "documents", "otchet-test", """---
title: Тестовый отчёт
slug: otchet-test
doc_kind: study_report
tags: [test]
---

## Описание
Подробности см. в [[nesushchestvuyushchiy-termin]].
""")
    issues = lint(wiki_dir)
    assert "broken-link" in [i.category for i in issues]


def test_orphan_page(wiki_dir):
    """Страница без входящих ссылок помечается как orphan."""
    from lint import lint
    _write_page(wiki_dir, "tools", "pm4py", """---
title: PM4Py
slug: pm4py
kind: library
tags: [python]
---

## Описание
Библиотека process mining, на которую пока никто не ссылается.
""")
    issues = lint(wiki_dir)
    assert len([i for i in issues if i.category == "orphan"]) >= 1


def test_valid_process_page_has_no_errors(wiki_dir):
    """Полностью валидная страница процесса не должна давать 🔴."""
    from lint import lint
    _write_page(wiki_dir, "processes", "obrabotka-obrashcheniy", """---
title: Обработка обращений клиентов
slug: obrabotka-obrashcheniy
code: П1002
kind: process
tags: [обращения, дзо]
---

## Описание
Процесс обработки входящих обращений клиентов.
""")
    issues = lint(wiki_dir)
    assert [i for i in issues if i.level == "🔴"] == []


def test_graph_edge_counts_as_incoming_link(wiki_dir):
    """Связанная через граф страница не должна считаться сиротой.

    Отношения модели живут во frontmatter и в edges.jsonl, а не [[wikilink]]'ами
    в теле — раньше из-за этого «сиротой» выглядела каждая страница.
    """
    from lint import lint
    _write_page(wiki_dir, "processes", "protsess-test", """---
title: Тестовый процесс
slug: protsess-test
code: П0001
kind: process
tags: [test]
---

## Описание
""")
    _write_page(wiki_dir, "studies", "proverka-test", """---
title: Проверка тестового процесса
slug: proverka-test
process: protsess-test
tags: [test]
---

## Данные
""")
    (wiki_dir / "graph" / "edges.jsonl").write_text(
        '{"from": "studies/proverka-test", "to": "processes/protsess-test",'
        ' "type": "investigates", "evidence": "", "date": "2026-08-07"}\n',
        encoding="utf-8",
    )
    orphans = [i for i in lint(wiki_dir) if i.category == "orphan"]
    assert "processes/protsess-test.md" not in [i.file for i in orphans]


def test_invalid_enum_value_is_reported(wiki_dir):
    """kind вне списка допустимых значений должен ловиться схемой."""
    from lint import lint
    _write_page(wiki_dir, "tools", "nevernyy-vid", """---
title: Инструмент с неверным видом
slug: nevernyy-vid
kind: telepathy
tags: [test]
---

## Описание
Значение kind отсутствует в схеме.
""")
    issues = lint(wiki_dir)
    assert any("kind" in i.message for i in issues)

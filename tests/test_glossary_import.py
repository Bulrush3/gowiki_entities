"""Тесты импорта глоссария ЦК PM в сущности вики."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
sys.path.insert(0, str(Path(__file__).parent.parent / "src" / "gowiki" / "tools"))

from glossary_import import (  # noqa: E402
    import_glossary,
    parse_glossary,
    split_name_and_aliases,
)
from wiki_writer import WikiBuilder  # noqa: E402


GLOSSARY = """### Глоссарий по домену знаний Process Mining

### 1. Основные понятия Process Mining

  * **Process Mining (PM, Анализ процессов, процесс майнинг)** – дисциплина на стыке data science и управления процессами.

  * **Проверка соответствия (Conformance Checking)** – сравнение процесса из лога с эталонной моделью.

### 3. Методологии PM

  * **CRISP-DM (Cross-Industry Standard Process for Data Mining)** – стандартная методология. Включает этапы: 1) Постановка задачи; 2) Понимание данных; 3) Моделирование.

### 4. Методы и алгоритмы

  * **Алгоритм Alpha (Alpha Algorithm)** – алгоритм обнаружения процессов (Process Discovery) для автоматического построения моделей.

### 5. Модели процессов

  * **Сеть Петри (Petri Net)** – математическая модель процессов.

### 7. Основные типы неэффективностей и анализ отклонений

  * **Зацикленность** – любой случай повторного возникновения операции.

  * **Зацикленность «в себя»** – повторение этапа вслед за таким же этапом.

  * **Узкое место (Bottleneck)** – место в процессе, вызывающее систематические задержки.

  * **Нестандартизированный (ручной) этап** – операция со стабильно высокой длительностью выполнения из-за человеческого фактора.

  * **Аномалия (Outlier)** – редкое событие, существенно отклоняющееся от нормального поведения процесса.

### 8. Инструменты и технологии

  * **PM4Py** – библиотека на Python для анализа бизнес-процессов.
"""


def _build() -> WikiBuilder:
    import tempfile
    builder = WikiBuilder()
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "Глоссарий.md"
        path.write_text(GLOSSARY, encoding="utf-8")
        import_glossary(path, builder)
    return builder


# ---------------------------------------------------------------------------
# Разбор
# ---------------------------------------------------------------------------

def test_entries_carry_their_section():
    entries = parse_glossary(GLOSSARY)
    by_name = {e["name"]: e for e in entries}
    assert by_name["Process Mining"]["section_num"] == 1
    assert by_name["Зацикленность"]["section_num"] == 7
    assert by_name["PM4Py"]["section_num"] == 8


def test_aliases_come_from_parentheses():
    """Синонимы — единственный способ связать русский термин с английским."""
    name, aliases = split_name_and_aliases("Проверка соответствия (Conformance Checking)")
    assert name == "Проверка соответствия"
    assert aliases == ["Conformance Checking"]


def test_multiple_aliases_are_split():
    name, aliases = split_name_and_aliases(
        "Process Mining (PM, Анализ процессов, процесс майнинг)")
    assert name == "Process Mining"
    assert aliases == ["PM", "Анализ процессов", "процесс майнинг"]


def test_name_without_parentheses_has_no_aliases():
    assert split_name_and_aliases("Зацикленность") == ("Зацикленность", [])


# ---------------------------------------------------------------------------
# Раскладка по сущностям
# ---------------------------------------------------------------------------

def test_glossary_sections_map_to_entity_kinds():
    """Структура глоссария сама задаёт вид сущности — угадывать не нужно."""
    kinds = {p.frontmatter["title"]: p.kind for p in _build().pages.values()}
    assert kinds["Process Mining"] == "terms"
    assert kinds["CRISP-DM"] == "methodologies"
    assert kinds["Алгоритм Alpha"] == "methods"
    assert kinds["Сеть Петри"] == "methods"
    assert kinds["Зацикленность"] == "inefficiency_types"
    assert kinds["PM4Py"] == "tools"


def test_inefficiency_category_prefers_the_title():
    """У «ручного этапа» в определении есть «длительность» — но он manual."""
    pages = {p.frontmatter["title"]: p for p in _build().pages.values()
             if p.kind == "inefficiency_types"}
    assert pages["Зацикленность"].frontmatter["category"] == "loop"
    assert pages["Узкое место"].frontmatter["category"] == "bottleneck"
    assert pages["Нестандартизированный (ручной) этап"].frontmatter["category"] == "manual"


def test_anomaly_is_not_a_compliance_breach():
    """Регресс: «отклоняющееся от нормального поведения» ловилось как регламент."""
    pages = {p.frontmatter["title"]: p for p in _build().pages.values()
             if p.kind == "inefficiency_types"}
    assert pages["Аномалия"].frontmatter["category"] != "compliance"


def test_method_kind_from_definition():
    pages = {p.frontmatter["title"]: p for p in _build().pages.values()
             if p.kind == "methods"}
    assert pages["Алгоритм Alpha"].frontmatter["kind"] == "discovery"
    assert pages["Сеть Петри"].frontmatter["kind"] == "notation"


# ---------------------------------------------------------------------------
# Столкновение слагов
# ---------------------------------------------------------------------------

def test_similar_titles_do_not_merge():
    """«Зацикленность» и «Зацикленность „в себя“» дают один слаг.

    Слагификатор отбрасывает стоп-слова, поэтому разные термины совпадают.
    Для справочника это молчаливая потеря записи, так что страницы разводятся.
    """
    titles = {p.frontmatter["title"] for p in _build().pages.values()
              if p.kind == "inefficiency_types"}
    assert "Зацикленность" in titles
    assert "Зацикленность «в себя»" in titles


def test_all_entries_become_pages():
    builder = _build()
    entries = parse_glossary(GLOSSARY)
    pages = [p for p in builder.pages.values() if p.kind != "documents"]
    assert len(pages) == len(entries)


# ---------------------------------------------------------------------------
# Связи с документом-глоссарием
# ---------------------------------------------------------------------------

def test_terms_are_defined_by_the_glossary():
    builder = _build()
    defines = {e["to"] for e in builder.edges if e["type"] == "defines"}
    assert any(node.startswith("terms/") for node in defines)
    assert all(node.startswith("terms/") for node in defines)


def test_non_terms_use_describes():
    """Схема допускает defines только на terms."""
    builder = _build()
    describes = {e["to"].split("/")[0]
                 for e in builder.edges if e["type"] == "describes"}
    assert "inefficiency_types" in describes
    assert "terms" not in describes
    assert builder.rejected_edges == []

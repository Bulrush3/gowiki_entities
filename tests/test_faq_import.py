"""Тесты импорта FAQ ЦК PM: регламенты и признаки/критерии редизайна."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
sys.path.insert(0, str(Path(__file__).parent.parent / "src" / "gowiki" / "tools"))

from faq_import import (  # noqa: E402
    extract_redesign_list,
    import_faq,
    is_definition,
    parse_faq,
)
from wiki_writer import WikiBuilder  # noqa: E402


FAQ = """# Вопросы по БЗ ЦК по Process Mining

## Определения и основы Process Mining

* Вопрос: Что такое Process Mining (PM)?
> Ответ: Process Mining — дисциплина на стыке data science и управления процессами.

* Вопрос: Какие неэффективности процесса выявляются с помощью PM исследований?
> Ответ: В результате PM исследования возможно выявление следующих неэффективностей, которые свидетельствуют о необходимости редизайна процесса или его этапов:
>
>1. Отсутствие логирования ключевых этапов процесса, ручные этапы процесса.
>
>2. Критичное несоответствие эталонному описанию процесса.
>
>3. Неоднократные зацикливания этапов, приводящие к росту длительности.

## Требования к результатам

* Вопрос: Где взять шаблон отчета о применении Process Mining?
> Ответ: Шаблон отчета размещен на странице ЦК PM в разделе Документы.

* Вопрос: Какой срок установлен для размещения отчёта?
> Ответ: Не позднее 10-ти календарных дней.
"""

# Тот же перечень, но в методологическом документе и словом «критериев».
METHODOLOGY_DOC = """### Проведение PM исследований СВА ###

В результате PM исследования возможно выявление следующих критериев/признаков,
которые свидетельствуют о необходимости редизайна процесса или его этапов:
1. Отсутствие логирования ключевых этапов процесса.
2. Критичное несоответствие эталонному описанию процесса.
3. Неоднократные зацикливания этапов.

Далее идёт обычный текст, не входящий в перечень.
"""


def _build_from_faq() -> WikiBuilder:
    import tempfile
    builder = WikiBuilder()
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "FAQ.md"
        path.write_text(FAQ, encoding="utf-8")
        import_faq(path, builder)
    builder.add_backlinks()
    return builder


# ---------------------------------------------------------------------------
# Разбор
# ---------------------------------------------------------------------------

def test_faq_splits_into_question_answer_pairs():
    entries = parse_faq(FAQ)
    questions = [e["question"] for e in entries]
    assert any("шаблон отчета" in q for q in questions)
    answer = next(e["answer"] for e in entries if "шаблон отчета" in e["question"])
    assert "разделе Документы" in answer


def test_definition_questions_are_recognised():
    assert is_definition("Что такое Process Mining (PM)?")
    assert not is_definition("Где взять шаблон отчета?")


# ---------------------------------------------------------------------------
# Регламенты
# ---------------------------------------------------------------------------

def test_regulations_become_procedures_definitions_are_skipped():
    kinds = [p.kind for p in _build_from_faq().pages.values()]
    procedures = [p for p in _build_from_faq().pages.values() if p.kind == "procedures"]
    titles = {p.frontmatter["title"] for p in procedures}
    # регламент про шаблон отчёта попал
    assert any("шаблон" in t.lower() for t in titles)
    # определение «что такое PM» — нет
    assert not any("что такое" in t.lower() for t in titles)


def test_procedure_keeps_question_and_answer_in_body():
    proc = next(p for p in _build_from_faq().pages.values()
                if p.kind == "procedures" and "шаблон" in p.frontmatter["title"].lower())
    assert "## Вопрос" in proc.body
    assert "## Ответ" in proc.body


# ---------------------------------------------------------------------------
# Признаки / критерии редизайна — оба запроса Марии
# ---------------------------------------------------------------------------

def test_redesign_signals_become_inefficiency_types():
    types = [p for p in _build_from_faq().pages.values()
             if p.kind == "inefficiency_types"]
    titles = {p.frontmatter["title"] for p in types}
    assert any("зацикливания" in t.lower() for t in titles)


def test_redesign_types_carry_both_search_tags():
    """Мария ищет и «критерии», и «редизайн» — по обоим должно находиться."""
    types = [p for p in _build_from_faq().pages.values()
             if p.kind == "inefficiency_types"]
    example = next(iter(types))
    assert "признак редизайна" in example.frontmatter["tags"]
    assert "критерий неэффективности" in example.frontmatter["tags"]


def test_looping_signal_is_categorised_as_loop():
    """«Неоднократные зацикливания» — это loop, а не duration."""
    types = {p.frontmatter["title"]: p for p in _build_from_faq().pages.values()
             if p.kind == "inefficiency_types"}
    looping = next(p for t, p in types.items() if "зацикливания" in t.lower())
    assert looping.frontmatter["category"] == "loop"


def test_same_list_lifts_from_a_methodology_document():
    """Тот же перечень лежит в doc_101 под словом «критериев» — поднять и оттуда."""
    items = extract_redesign_list(METHODOLOGY_DOC)
    assert len(items) == 3
    assert "Далее идёт обычный текст" not in " ".join(items)


def test_no_redesign_list_in_unrelated_text():
    assert extract_redesign_list("Обычный документ без перечня признаков.") == []

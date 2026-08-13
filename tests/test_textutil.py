"""Тесты юникод-безопасных утилит (кириллица).

Фиксируют поведение, из-за отсутствия которого инструмент не работал на
русскоязычной базе знаний: слаги схлопывались в "untitled", поиск по вики
возвращал пустой список, а сопоставление с глоссарием никогда не срабатывало.
"""
from __future__ import annotations

from gowiki.tools import textutil


# ---------------------------------------------------------------------------
# Слаги
# ---------------------------------------------------------------------------

def test_slug_from_russian_title_is_not_untitled():
    """Регресс: любой русский заголовок раньше давал 'untitled'.

    Это ломало дедупликацию — она идёт по слагу, поэтому все документы,
    кроме первого, молча пропускались как уже загруженные.
    """
    assert textutil.slugify("Анализ узких мест") == "analiz-uzkih-mest"


def test_different_russian_titles_give_different_slugs():
    titles = [
        "Анализ узких мест",
        "Проверка соответствия",
        "Зацикленность «Пинг-понг»",
        "Оценка качества данных лога",
    ]
    slugs = {textutil.slugify(t) for t in titles}
    assert len(slugs) == len(titles)
    assert "untitled" not in slugs


def test_english_slugs_unchanged():
    """Слаги уже существующих англоязычных страниц не должны поехать."""
    assert textutil.slugify("Attention Is All You Need") == "attention-all-you-need"
    assert textutil.slugify("Token Replay Method") == "token-replay-method"


def test_slug_is_ascii_and_url_safe():
    slug = textutil.slugify("Отчёт о результатах применения методологии")
    assert slug.isascii()
    assert all(c.isalnum() or c == "-" for c in slug)


def test_slug_falls_back_to_untitled_only_when_empty():
    assert textutil.slugify("") == "untitled"
    assert textutil.slugify("!!! ???") == "untitled"


# ---------------------------------------------------------------------------
# Токенизация запросов
# ---------------------------------------------------------------------------

def test_russian_query_produces_tokens():
    """Регресс: `gowiki ask` по-русски не находил ничего — токенов было 0."""
    tokens = textutil.tokenize_query("Что такое зацикленность?")
    assert tokens == ["зацикленность"]


def test_query_drops_stopwords_but_keeps_domain_words():
    tokens = textutil.tokenize_query("Какие отклонения выявлялись в процессе?")
    assert "отклонения" in tokens
    assert "процессе" in tokens
    assert "какие" not in tokens


# ---------------------------------------------------------------------------
# Нормализация и сходство
# ---------------------------------------------------------------------------

def test_normalize_preserves_cyrillic():
    """Регресс: нормализация вырезала кириллицу целиком, оставляя ''."""
    assert textutil.normalize_text("Сеть Петри") == "сеть петри"


def test_stem_collapses_russian_inflections():
    assert textutil.stem("узких") == textutil.stem("узкое")
    assert textutil.stem("процессов") == textutil.stem("процесса")
    assert textutil.stem("отклонения") == textutil.stem("отклонений")


def test_stem_leaves_latin_untouched():
    assert textutil.stem("petri") == "petri"
    assert textutil.stem("conformance") == "conformance"


def test_similar_russian_phrases_pass_match_threshold():
    """Порог привязки к глоссарию в phase1/_find_similar_foundation — 0.40."""
    assert textutil.jaccard("Анализ узких мест", "Узкое место") >= 0.40


def test_unrelated_phrases_score_zero():
    assert textutil.jaccard("Сеть Петри", "Оценка качества данных") == 0.0

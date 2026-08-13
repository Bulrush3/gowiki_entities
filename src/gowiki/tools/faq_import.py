#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Импорт FAQ ЦК PM в сущности вики.

Зачем отдельно от глоссария
---------------------------
FAQ распадается на две части. Определения (что такое PM, CRISP-DM, инструменты)
дублируют глоссарий и сюда не берутся. А регламентная часть — как провести
исследование, где взять шаблон отчёта, куда его разместить, в какие сроки,
к кому обращаться — не лежит больше нигде: ни в глоссарии, ни в отчётах.

Отдельно разбирается ответ на вопрос «Какие неэффективности процесса
выявляются с помощью PM исследований». В нём девять пронумерованных пунктов,
и вводная фраза называет их признаками необходимости редизайна процесса. Это
единственное место в базе, где такой перечень есть, поэтому пункты попадают в
справочник типов неэффективностей с пометкой «признак редизайна».

Использование
-------------
    python faq_import.py FAQ.md --wiki wiki/
"""

from __future__ import annotations

import argparse
import re
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

try:
    from gowiki.tools import textutil
    from gowiki.tools.glossary_import import INEFFICIENCY_CATEGORIES, _match_kind
    from gowiki.tools.wiki_writer import WikiBuilder
except ImportError:  # запуск как отдельный скрипт
    import textutil  # type: ignore
    from glossary_import import INEFFICIENCY_CATEGORIES, _match_kind  # type: ignore
    from wiki_writer import WikiBuilder  # type: ignore


_SECTION_RE = re.compile(r"^#{2,4}\s*(?P<title>.+?)\s*$")
_QUESTION_RE = re.compile(r"^\s*[*-]\s*Вопрос\s*:\s*(?P<text>.+?)\s*$", re.IGNORECASE)
_ANSWER_LINE_RE = re.compile(r"^\s*>\s?(?P<text>.*)$")
_NUMBERED_RE = re.compile(r"^\s*(?P<num>\d{1,2})[.)]\s+(?P<text>.+)$")

# Перечень признаков/критериев редизайна. Один и тот же список из девяти
# пунктов лежит в двух местах — в FAQ и в методологическом документе
# doc_101 — и назван то «признаками», то «критериями». Оба слова кладём в
# теги, потому что по обоим будут искать (это прямые запросы Марии).
_REDESIGN_QUESTION_RE = re.compile(r"неэффективност\w*\s+процесса\s+выявля", re.IGNORECASE)
# Между «критериев/признаков» и «редизайна процесса» стоит оборот «которые
# свидетельствуют о необходимости» — это ~60 символов и может быть с переносом
# строки, поэтому допускаем любые символы, а не только не-точку.
_REDESIGN_INTRO_RE = re.compile(
    r"(критери\w*|признак\w*)[\s\S]{0,80}?редизайн\w*\s+процесс", re.IGNORECASE
)
REDESIGN_TAG = "признак редизайна"
CRITERIA_TAG = "критерий неэффективности"
_REDESIGN_TAGS = [REDESIGN_TAG, CRITERIA_TAG]

# Определения из FAQ дублируют глоссарий — берём только регламентную часть.
_DEFINITION_RE = re.compile(
    r"^\s*(что такое|что это|расскажи про|какие цели|что ты умеешь)", re.IGNORECASE
)

_TITLE_CUT_RE = re.compile(r"^([^,(:;]{8,90})")


def parse_faq(text: str) -> list[dict]:
    """Разобрать FAQ -> [{section, question, answer}]."""
    entries: list[dict] = []
    section = ""
    question: str | None = None
    answer: list[str] = []

    def flush() -> None:
        if question:
            entries.append({
                "section": section,
                "question": question,
                "answer": "\n".join(answer).strip(),
            })

    for line in text.splitlines():
        heading = _SECTION_RE.match(line)
        asked = _QUESTION_RE.match(line)
        replied = _ANSWER_LINE_RE.match(line)

        if asked:
            flush()
            question, answer = asked.group("text"), []
            continue
        if heading and not replied:
            flush()
            question, answer = None, []
            section = heading.group("title")
            continue
        if replied and question:
            body = replied.group("text")
            body = re.sub(r"^\s*Ответ\s*:\s*", "", body, flags=re.IGNORECASE)
            answer.append(body)

    flush()
    return entries


def _short_title(text: str, limit: int = 90) -> str:
    """Короткий заголовок пункта: до первой запятой, скобки или двоеточия."""
    cleaned = " ".join(text.split())
    match = _TITLE_CUT_RE.match(cleaned)
    title = (match.group(1) if match else cleaned).strip(" .;:")
    return title if len(title) <= limit else title[:limit].rsplit(" ", 1)[0] + "…"


def redesign_signals(answer: str) -> list[str]:
    """Достать пронумерованные пункты перечня признаков редизайна."""
    items: list[str] = []
    for line in answer.splitlines():
        match = _NUMBERED_RE.match(line)
        if match:
            items.append(" ".join(match.group("text").split()))
    return items


def extract_redesign_list(text: str) -> list[str]:
    """Найти в произвольном тексте перечень признаков/критериев редизайна.

    Ищет вводную фразу («...критериев/признаков... редизайна процесса...») и
    забирает идущие следом пронумерованные пункты. Нужно, чтобы тот же список
    поднимался не только из FAQ, но и из методологических документов, где он
    повторён дословно (doc_101).
    """
    match = _REDESIGN_INTRO_RE.search(text)
    if not match:
        return []
    tail = text[match.end():]
    items: list[str] = []
    for line in tail.splitlines():
        numbered = _NUMBERED_RE.match(line.replace("\t", " "))
        if numbered:
            items.append(" ".join(numbered.group("text").split()))
        elif items and line.strip() and not line.strip().startswith(("-", "*")):
            break  # перечень кончился — пошёл обычный текст
    return items


def add_redesign_types(builder: WikiBuilder, items: list[str],
                       source_slug: str) -> int:
    """Записать пункты перечня как типы неэффективностей. Возвращает число новых."""
    from glossary_import import INEFFICIENCY_CATEGORIES as _CATS, _match_kind as _mk

    added = 0
    for item in items:
        title = _short_title(item)
        slug = textutil.slugify(title)
        if not slug or slug == "untitled":
            continue
        # distinct не ставим: тот же перечень лежит и в FAQ, и в doc_101 —
        # одинаковые пункты должны слиться в один узел, а не задвоиться.
        node = builder.add_page(
            "inefficiency_types", slug,
            {
                "title": title,
                "slug": slug,
                "aliases": [],
                "definition": item[:600],
                "category": _mk(_CATS, title, item),
                "source_document": source_slug,
                "detected_by": [],
                "tags": list(_REDESIGN_TAGS),
            },
            f"## Определение\n\n{item}\n",
        )
        builder.add_edge(
            builder_document_id(builder, source_slug), node, "describes",
            evidence="перечень признаков/критериев редизайна процесса")
        added += 1
    return added


def builder_document_id(builder: WikiBuilder, source_slug: str) -> str:
    """Гарантировать наличие узла документа-источника и вернуть его id."""
    node_id = f"documents/{source_slug}"
    if node_id not in builder.pages:
        builder.add_page(
            "documents", source_slug,
            {"title": source_slug, "slug": source_slug,
             "doc_kind": "methodology", "tags": []},
            "## Описание\n")
    return node_id


def is_definition(question: str) -> bool:
    """Определения дублируют глоссарий — их в регламенты не берём."""
    return bool(_DEFINITION_RE.match(question.strip()))


def import_faq(path: Path, builder: WikiBuilder,
               source_slug: str = "faq-tsk-pm") -> dict[str, int]:
    """Добавить регламенты и признаки редизайна в сборщик."""
    entries = parse_faq(path.read_text(encoding="utf-8"))

    document_id = builder.add_page(
        "documents", source_slug,
        {
            "title": "FAQ ЦК PM",
            "slug": source_slug,
            "doc_kind": "methodology",
            "source_file": path.name,
            "tags": [],
            "date_added": date.today().isoformat(),
        },
        "## Описание\n\nЧасто задаваемые вопросы по проведению PM-исследований.\n",
    )

    counts: dict[str, int] = {"procedures": 0, "inefficiency_types": 0, "skipped": 0}

    for entry in entries:
        question, answer = entry["question"], entry["answer"]
        if not question or not answer:
            continue

        # Перечень признаков/критериев редизайна.
        if _REDESIGN_QUESTION_RE.search(question):
            counts["inefficiency_types"] += add_redesign_types(
                builder, redesign_signals(answer), source_slug)

        if is_definition(question):
            counts["skipped"] += 1
            continue

        slug = textutil.slugify(question)
        if not slug or slug == "untitled":
            continue
        # Вопрос про неэффективности помечаем теми же тегами: в его ответе и
        # сказано про редизайн, значит по словам «редизайн»/«критерий» он тоже
        # должен находиться, а не только девять пунктов из него.
        tags = list(_REDESIGN_TAGS) if _REDESIGN_QUESTION_RE.search(question) else []
        node = builder.add_page(
            "procedures", slug,
            {
                "title": _short_title(question, 110),
                "slug": slug,
                "question": question,
                "section": entry["section"],
                "source_document": source_slug,
                "tags": tags,
            },
            f"## Вопрос\n\n{question}\n\n## Ответ\n\n{answer}\n",
            distinct=True,
        )
        builder.add_edge(document_id, node, "describes",
                         evidence=f"раздел FAQ: {entry['section']}")
        counts["procedures"] += 1

    return counts


def main() -> int:
    parser = argparse.ArgumentParser(description="Импорт FAQ ЦК PM в вики.")
    parser.add_argument("faq", help="путь к FAQ.md")
    parser.add_argument("--wiki", default="wiki", help="папка вики")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    path = Path(args.faq)
    if not path.is_file():
        print(f"ОШИБКА: файл не найден: {path}", file=sys.stderr)
        return 1

    builder = WikiBuilder()
    counts = import_faq(path, builder)
    builder.add_backlinks()
    builder.write(Path(args.wiki), dry_run=args.dry_run)

    print(f"Регламентов:          {counts['procedures']}")
    print(f"Признаков редизайна:  {counts['inefficiency_types']}")
    print(f"Пропущено определений: {counts['skipped']} (дублируют глоссарий)")
    return 0


if __name__ == "__main__":
    sys.exit(main())

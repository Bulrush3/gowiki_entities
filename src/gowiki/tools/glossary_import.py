#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Импорт глоссария ЦК PM в сущности вики.

Глоссарий уже структурирован, поэтому разбирается механически — модель здесь
не нужна. Более того, разделы глоссария сами задают вид сущности:

    1, 2, 6, 9, 10  понятия, виды PM, временной анализ, применение -> terms
    3               методологии (CRISP-DM, PM², Lifecycle)         -> methodologies
    4, 5            методы, алгоритмы и нотации                    -> methods
    7               типы неэффективностей                          -> inefficiency_types
    8               инструменты и технологии                       -> tools

Раздел 7 важнее прочих: это тот самый справочник, к которому потом
классифицируются находки из отчётов. Без него связка «находка → тип» не
собирается, и вопрос «в каких процессах встречалась зацикленность» остаётся
без ответа, потому что текст каждой находки уникален.

Синонимы в скобках попадают в aliases. Именно они связывают русский термин с
английским («Проверка соответствия» ↔ «Conformance Checking») — сравнением
строк такую пару не получить, а сопоставление по alias даёт точное совпадение.

Использование
-------------
    python glossary_import.py Глоссарий.md --wiki wiki/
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
    from gowiki.tools.wiki_writer import WikiBuilder
except ImportError:  # запуск как отдельный скрипт
    import textutil  # type: ignore
    from wiki_writer import WikiBuilder  # type: ignore


# ---------------------------------------------------------------------------
# Разбор глоссария
# ---------------------------------------------------------------------------

_SECTION_RE = re.compile(r"^#{2,4}\s*(?P<num>\d{1,2})\.\s*(?P<title>.+?)\s*$")
# * **Термин (синоним, синоним)** – определение
_ENTRY_RE = re.compile(
    r"^\s*[*-]\s*\*\*(?P<name>[^*]+?)\*\*\s*[–—-]\s*(?P<definition>.*)$"
)

# Раздел глоссария -> вид сущности вики.
SECTION_TO_KIND: dict[int, str] = {
    1: "terms",
    2: "terms",
    3: "methodologies",
    4: "methods",
    5: "methods",
    6: "terms",
    7: "inefficiency_types",
    8: "tools",
    9: "terms",
    10: "terms",
}

# Категория неэффективности по ключевым словам. Сначала правила применяются к
# названию и только потом к определению: название точнее. Иначе
# «Нестандартизированный (ручной) этап» уходит в duration, потому что в его
# определении упомянута «стабильно высокая длительность».
INEFFICIENCY_CATEGORIES: list[tuple[str, str]] = [
    # По основе, а не по конкретной форме: в базе встречаются и
    # «зацикленность», и «зацикливания».
    (r"зацикл|пинг-понг|rework|обратн\w+ поток|возврат", "loop"),
    (r"узкое место|bottleneck|очеред", "bottleneck"),
    (r"ручн|manual", "manual"),
    (r"последовательност|порядк\w*\s+операц|нарушен\w*\s+порядк"
     r"|несоответстви\w*\s+эталон|отсутстви\w*\s+обязательн", "sequence"),
    # «норм» без уточнения ловило «нормального поведения» и «нормированное
    # отклонение», из-за чего «Аномалия» становилась нарушением регламента.
    (r"норматив|регламент|комплаенс|compliance|\bфз\b|закон|прав\w+ клиент", "compliance"),
    (r"логирован|качеств\w+ данных|пропуск\w+ значен|дубл", "data_quality"),
    (r"вариативн|уникальн\w+ путь|разнообраз", "variability"),
    (r"длительн|долг\w+ цикл|дедлайн|простой|время выполнения", "duration"),
]

# Вид метода по тому, как он описан в глоссарии.
METHOD_KINDS: list[tuple[str, str]] = [
    (r"обнаружени\w+ процесс|process discovery", "discovery"),
    (r"проверк\w+ соответстви|conformance", "conformance"),
    (r"прогноз|predict|предсказ", "prediction"),
    (r"кластериз|классификац", "clustering"),
    (r"усовершенствован|enhancement", "enhancement"),
]

# Вид инструмента.
TOOL_KINDS: list[tuple[str, str]] = [
    (r"библиотек|python", "library"),
    (r"платформ", "platform"),
    (r"фреймворк|framework", "framework"),
    (r"нотаци|формат|стандарт", "modeling"),
]


def _match_kind(rules: list[tuple[str, str]], *texts: str, default: str = "other") -> str:
    """Применить правила к текстам по очереди: сначала точный, потом общий.

    Обычно передаётся (название, определение) — название задаёт вид точнее,
    а определение служит запасным вариантом.
    """
    for text in texts:
        if not text:
            continue
        for pattern, kind in rules:
            if re.search(pattern, text, re.IGNORECASE):
                return kind
    return default


def split_name_and_aliases(raw: str) -> tuple[str, list[str]]:
    """«Process Mining (PM, Анализ процессов)» -> ('Process Mining', [...]).

    Скобки в глоссарии почти всегда содержат синонимы: сокращение, английское
    название или разговорный вариант. Все они нужны как aliases — по ним
    находится термин, встреченный в документе в другом написании.
    """
    match = re.match(r"^(?P<name>[^(]+?)\s*\((?P<aliases>.+)\)\s*$", raw.strip())
    if not match:
        return raw.strip(), []

    name = match.group("name").strip()
    aliases: list[str] = []
    for part in re.split(r"[,;]", match.group("aliases")):
        alias = part.strip()
        if alias and alias.lower() != name.lower() and alias not in aliases:
            aliases.append(alias)
    return name, aliases


def parse_glossary(text: str) -> list[dict]:
    """Разобрать глоссарий -> список записей с разделом, названием и синонимами."""
    entries: list[dict] = []
    section_num, section_title = 0, ""

    for line in text.splitlines():
        section = _SECTION_RE.match(line)
        if section:
            section_num = int(section.group("num"))
            section_title = section.group("title").strip()
            continue

        entry = _ENTRY_RE.match(line)
        if not entry:
            continue

        name, aliases = split_name_and_aliases(entry.group("name"))
        definition = " ".join(entry.group("definition").split())
        if not name:
            continue

        entries.append({
            "section_num": section_num,
            "section": section_title,
            "name": name,
            "aliases": aliases,
            "definition": definition,
        })
    return entries


# ---------------------------------------------------------------------------
# Запись в вики
# ---------------------------------------------------------------------------

def import_glossary(path: Path, builder: WikiBuilder,
                    source_slug: str = "glossariy-tsk-pm") -> dict[str, int]:
    """Добавить записи глоссария в сборщик. Возвращает счётчики по видам."""
    entries = parse_glossary(path.read_text(encoding="utf-8"))

    document_id = builder.add_page(
        "documents", source_slug,
        {
            "title": "Глоссарий ЦК PM",
            "slug": source_slug,
            "doc_kind": "methodology",
            "source_file": path.name,
            "tags": [],
            "date_added": date.today().isoformat(),
        },
        "## Описание\n\nСправочник терминов предметной области.\n",
    )

    counts: dict[str, int] = {}
    for entry in entries:
        kind = SECTION_TO_KIND.get(entry["section_num"], "terms")
        slug = textutil.slugify(entry["name"])
        if not slug or slug == "untitled":
            continue

        name_text = " ".join([entry["name"], *entry["aliases"]])
        definition = entry["definition"]
        frontmatter: dict = {
            "title": entry["name"],
            "slug": slug,
            "aliases": entry["aliases"],
            "definition": entry["definition"][:600],
            "tags": [],
        }

        if kind == "terms":
            frontmatter["section"] = entry["section"]
            frontmatter["status"] = "glossary"
        elif kind == "inefficiency_types":
            frontmatter["category"] = _match_kind(
                INEFFICIENCY_CATEGORIES, name_text, definition)
            frontmatter["source_document"] = source_slug
            frontmatter["detected_by"] = []
        elif kind == "methods":
            frontmatter["kind"] = ("notation" if entry["section_num"] == 5
                                   else _match_kind(METHOD_KINDS, name_text, definition))
        elif kind == "methodologies":
            frontmatter["stages"] = _extract_stages(entry["definition"])
            frontmatter["description"] = entry["definition"][:600]
            frontmatter.pop("definition", None)
        elif kind == "tools":
            frontmatter["kind"] = _match_kind(TOOL_KINDS, name_text, definition)
            frontmatter["description"] = entry["definition"][:600]
            frontmatter.pop("definition", None)

        # Каждая запись глоссария — самостоятельный термин, слияния быть не
        # должно даже при совпадении слага.
        node = builder.add_page(
            kind, slug, frontmatter,
            f"## Определение\n\n{entry['definition']}\n",
            distinct=True,
        )
        counts[kind] = counts.get(kind, 0) + 1

        # Связь с глоссарием показывает, откуда взято определение.
        # Термины — «определяет», остальное — «описывает»: схема допускает
        # defines только на terms, а describes — на любую сущность.
        edge_type = "defines" if kind == "terms" else "describes"
        builder.add_edge(document_id, node, edge_type,
                         evidence=f"раздел глоссария: {entry['section']}")

    return counts


def _extract_stages(definition: str) -> list[str]:
    """Достать перечень этапов методологии («1. Planning 2. Extraction ...»)."""
    stages = re.findall(r"\d\)\s*([^,;.]{3,60})|\d\.\s+([A-ZА-Я][^,;.]{3,60})",
                        definition)
    result = [(a or b).strip() for a, b in stages]
    return [s for s in result if s][:10]


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main() -> int:
    parser = argparse.ArgumentParser(
        description="Импорт глоссария ЦК PM в вики.")
    parser.add_argument("glossary", help="путь к Глоссарий.md")
    parser.add_argument("--wiki", default="wiki", help="папка вики")
    parser.add_argument("--dry-run", action="store_true",
                        help="показать, что будет создано, ничего не записывая")
    args = parser.parse_args()

    path = Path(args.glossary)
    if not path.is_file():
        print(f"ОШИБКА: файл не найден: {path}", file=sys.stderr)
        return 1

    builder = WikiBuilder()
    counts = import_glossary(path, builder)
    builder.write(Path(args.wiki), dry_run=args.dry_run)

    print(f"Записей в глоссарии: {sum(counts.values())}")
    print()
    for kind, count in sorted(counts.items(), key=lambda kv: -kv[1]):
        print(f"  {kind:20} {count}")
    print()
    print(f"Связей: {len(builder.edges)}")
    if args.dry_run:
        print("\n--dry-run: ничего не записано.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

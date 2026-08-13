#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Запись разобранных отчётов в страницы вики и связи графа.

Что делает
----------
Берёт результат ``report_parser`` и раскладывает его по сущностям схемы:
документы, исследования, процессы, источники данных, инструменты, находки,
узлы онтологии — плюс связи между ними.

Никакой генерации здесь нет: значение поля отчёта становится полем страницы.
Всё воспроизводимо и проверяемо — для внутреннего аудита это важнее, чем
красота формулировок. Смысловые задачи (классификация находок по типам
неэффективностей, разбор справочных документов) решаются отдельно и моделью.

Дедупликация
------------
Узел графа создаётся один раз на сущность: одна и та же реплика, упомянутая
в трёх исследованиях, должна быть одним узлом с тремя входящими связями, а не
тремя узлами. Ключ дедупликации — слаг, поэтому названия приводятся к
каноническому виду до его вычисления.

Использование
-------------
    python wiki_writer.py <папка_с_документами> --wiki wiki/
    python wiki_writer.py <папка_с_документами> --wiki wiki/ --dry-run
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from runtime.loader import (  # noqa: E402
    ENTITY_DIRS,
    VALID_EDGE_TYPES,
    edge_endpoint_matches,
)

try:
    from gowiki.tools import textutil, report_parser
except ImportError:  # запуск как отдельный скрипт
    import textutil  # type: ignore
    import report_parser  # type: ignore


# ---------------------------------------------------------------------------
# Приведение названий инструментов к каноническому виду
# ---------------------------------------------------------------------------

# В отчётах один и тот же инструмент записан десятком способов: «Платформа
# Process Mining от Сбер», «... от Сбербанка», «Sber Process Mining». Без
# сведения к одному названию граф рассыпается на несвязанные узлы — вместо
# одного инструмента с сотней связей получается сто инструментов с одной.
#
# Порядок важен: более частные образцы идут раньше общих.
TOOL_CANONICAL: list[tuple[str, str, str]] = [
    (r"pm4py",                              "PM4Py",                            "library"),
    (r"библиотек\w*\s+sberpm|sberpm\s*\(|^sberpm$",
                                            "SberPM",                           "library"),
    (r"платформ\w*\s+process\s+mining|платформ\w*\s+pm\b|process\s+mining\s+от\s+сбер"
     r"|sber\s+process\s+mining|\bsberpm\b",
                                            "Платформа Process Mining от Сбер", "platform"),
    (r"\bdqa\b|data\s+quality\s+audit|качеств\w*\s+данных\b.*\bинструмент",
                                            "DQA",                              "library"),
    (r"datalab",                            "DataLab AI",                       "platform"),
    (r"\baris\b",                           "ARIS",                             "modeling"),
    (r"excel",                              "MS Excel",                         "spreadsheet"),
    (r"\bpython\b|pandas|numpy|polars|pyspark",
                                            "Python",                           "library"),
    (r"\bsql\b|hadoop|hive|greenplum",      "SQL",                              "library"),
    (r"qlik",                               "Qlik",                             "platform"),
    (r"superset",                           "Superset",                         "platform"),
    (r"confluence",                         "Confluence",                       "other"),
    (r"\bprom\b",                           "ProM",                             "platform"),
    (r"celonis",                            "Celonis",                          "platform"),
    (r"disco",                              "Disco",                            "platform"),
]

_TOOL_PATTERNS = [(re.compile(p, re.IGNORECASE), name, kind)
                  for p, name, kind in TOOL_CANONICAL]


def canonical_tool(raw: str) -> tuple[str, str] | None:
    """Название инструмента -> (каноническое имя, вид), либо None.

    None означает «это не название инструмента»: в поле «Инструменты» часть
    отчётов пишет не список, а фразу вроде «Произведён анализ траекторий
    выполнения процесса». Такие куски в граф пускать нельзя — они превращаются
    в узлы-призраки, которые ни с чем не связаны и засоряют выдачу.
    """
    for pattern, name, kind in _TOOL_PATTERNS:
        if pattern.search(raw):
            return name, kind

    candidate = raw.strip(" .;")
    # Неопознанное название сохраняем, только если оно похоже на название, а
    # не на предложение: короткое и без глагольных окончаний.
    if not candidate or len(candidate) > 45 or len(candidate.split()) > 4:
        return None
    if re.search(r"\w+(ется|ются|лся|лись|ован|ена|ено|ены)\b", candidate, re.I):
        return None
    # Требуем латиницу: все инструменты в базе названы латиницей (PM4Py, DQA,
    # SberPM, Excel, Python, ARIS, DataLab, Deepseek), а чисто кириллические
    # значения в этом поле на проверку оказались не инструментами, а функциями
    # платформы («Граф», «Фильтры», «Количество операций и переходов»).
    # Отброшенное печатается в отчёте — если появится инструмент с русским
    # названием, это будет видно и правило можно будет смягчить.
    if not re.search(r"[A-Za-z]{3}", candidate):
        return None
    return candidate.capitalize(), "other"


DROPPED_TOOL_VALUES: list[str] = []


# ---------------------------------------------------------------------------
# Приведение источников данных
# ---------------------------------------------------------------------------

# Идентификатор реплики: latin/кириллица с подчёркиваниями и точками, без
# пробелов — «custom_rozn_sbolpro.sbol_events», «ЕКС_internal_eks_ibs».
# По нему реплика отличается от прозаического описания вроде
# «Аналитические витрины канала Гамма, таблица ... (ключ — case_id)».
_REPLICA_ID_RE = re.compile(r"^[^\s,;]*[_.][^\s,;]*$")

_EMPTY_VALUES = {"", "-", "—", "–", "нет", "отсутствует", "отсутствуют",
                 "не применимо", "н/д", "реплики отсутствуют",
                 "нет других источников"}


# Отрицание в начале значения означает «источника нет»: «Нет дополнительных
# источников», «не использовались». Проверять это обязательно до вычисления
# слага — слагификатор выбрасывает «нет» как стоп-слово, и от фразы остаётся
# «дополнительных источников», неотличимое от названия.
_ABSENT_RE = re.compile(r"^\s*(нет|не|без)\b|^\s*отсутству", re.IGNORECASE)


def _is_empty(value: str) -> bool:
    normalized = " ".join((value or "").lower().split()).strip(" .;:")
    if normalized in _EMPTY_VALUES:
        return True
    return bool(_ABSENT_RE.match(normalized))


DROPPED_SOURCE_VALUES: list[str] = []

# Глагольные обороты и отрицания, по которым видно предложение, а не название.
# Отрицание ловится по окончанию глагола, а не по списку основ: в отчётах
# встречаются «не потребовались», «не использовалось», «не привлекались» —
# перечислять их корни бессмысленно.
_PROSE_RE = re.compile(
    r"\bне\s+\w{3,}(лись|лось|лся|лась|ались|ется|ются|али|ало)\b"
    r"|\w+(ется|ются|лся|лись|ован|ена|ено|ены|лось|ались|овано)\b"
    r"|\bполучен|\bизвлечен|\bсформирован|\bотсутству|\bвыгружа|\bбрали\b",
    re.IGNORECASE,
)


def _looks_like_prose(value: str) -> bool:
    """Отличить фразу от названия источника.

    Поле «Другое» половина отчётов заполняет предложениями: «дополнительных
    источников не использовалось», «выгрузка получена от владельца процесса».
    В графе они становятся узлами с десятком связей и читаются как настоящий
    общий источник данных, которым не являются.

    Длина — плохой признак сама по себе: «Витрина данных - GP ПКАП Блока Сеть
    продаж» это семь слов и настоящий источник. Поэтому решает наличие
    глагольного оборота, а порог по длине оставлен только как страховка от
    целых абзацев.
    """
    if len(value.split()) > 12 or len(value) > 110:
        return True
    return bool(_PROSE_RE.search(value))


# Латинские буквы, неотличимые на вид от кириллических. В корпоративных
# данных «АС» и «AC» встречаются вперемешку и выглядят одинаково, из-за чего
# одна система превращается в два узла графа. В ключе дедупликации латиница
# складывается с кириллицей; отображаемое название при этом не меняется.
_CONFUSABLES = str.maketrans({
    "a": "а", "c": "с", "e": "е", "o": "о", "p": "р", "x": "х", "y": "у",
    "b": "ь", "h": "н", "k": "к", "m": "м", "t": "т",
})


def _normalize_key(value: str) -> str:
    """Ключ дедупликации: без пунктуации, регистра и путаницы алфавитов.

    Одна и та же система пишется как «АС ЕФС.ФЛ.Платформа» и
    «АС ЕФС ФЛ Платформа», «АРМ SberTone» и «APM SberTone» — по ключу это
    одно и то же.
    """
    lowered = re.sub(r"[._/\\-]+", " ", value.lower()).translate(_CONFUSABLES)
    return " ".join(re.sub(r"[^\w\s]", " ", lowered).split())


def split_systems(value: str) -> list[str]:
    """Разбить перечисление систем на отдельные названия.

    «АС ЕФС, АС ВиС, СБОЛ» -> три системы. Без этого в графе появляется узел
    на каждое сочетание систем, а не на каждую систему.
    """
    parts = re.split(r"[;,]", value)
    result: list[str] = []
    for part in parts:
        name = part.strip(" .;–—-")
        if name and not _is_empty(name) and len(name) > 1:
            result.append(name)
    return result


def normalize_replica(value: str) -> str:
    """Свести описание реплики к её идентификатору, если он есть.

    «custom_rozn_sbolpro.sbol_events по подписке в АС Супермаркет данных…»
    -> «custom_rozn_sbolpro.sbol_events». Остальное — пояснение, которое у
    каждого исследования своё и мешает узлам склеиться.
    """
    head = value.strip().split(maxsplit=1)
    if head and _REPLICA_ID_RE.match(head[0].strip(",;.")):
        return head[0].strip(",;.")
    return value.strip()


def data_sources_of_block(systems: list[str], replicas: list[str],
                          others: list[str]) -> list[tuple[str, str]]:
    """Собрать источники блока -> [(название, вид), ...] без дублей."""
    collected: list[tuple[str, str]] = []

    for value in systems:
        for name in split_systems(value):
            collected.append((name, "system"))
    for value in replicas:
        name = normalize_replica(value)
        if name and not _is_empty(name):
            collected.append((name, "replica"))
    for value in others:
        # Прозу проверяем до разбиения: «Дополнительных источников, кроме
        # указанных, не использовалось» режется по запятым, и обрывок
        # «Дополнительных источников» выглядит как настоящее название.
        if _is_empty(value) or _looks_like_prose(value):
            DROPPED_SOURCE_VALUES.append(value)
            continue
        for name in split_systems(value):
            if _is_empty(name) or _looks_like_prose(name):
                DROPPED_SOURCE_VALUES.append(name)
                continue
            collected.append((name, "other"))

    unique: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for name, kind in collected:
        key = (_normalize_key(name), kind)
        if key not in seen:
            seen.add(key)
            unique.append((name, kind))
    return unique


def tools_of_block(raw_tools: list[str]) -> list[tuple[str, str]]:
    """Собрать инструменты блока: известные — из всего текста поля, остальные —
    из перечисления.

    Известные ищутся по всему значению целиком, потому что их часто упоминают
    внутри фразы («исследование проводилось с помощью платформы Process
    Mining»), где разбиение по запятым их бы разорвало.
    """
    joined = " ; ".join(raw_tools)
    found: list[tuple[str, str]] = []

    for pattern, name, kind in _TOOL_PATTERNS:
        if pattern.search(joined) and (name, kind) not in found:
            found.append((name, kind))

    known_names = {name for _, name, _ in _TOOL_PATTERNS}
    for raw in raw_tools:
        if any(p.search(raw) for p, _, _ in _TOOL_PATTERNS):
            continue
        resolved = canonical_tool(raw)
        if resolved is None:
            DROPPED_TOOL_VALUES.append(raw.strip(" .;"))
            continue
        if resolved[0] not in known_names and resolved not in found:
            found.append(resolved)
    return found


# ---------------------------------------------------------------------------
# Сборка страниц и связей
# ---------------------------------------------------------------------------

_MAX_TITLE = 90

# Список страниц, созданных прошлым прогоном. Нужен для --clean: только по
# нему инструмент понимает, что создал он сам, а что появилось иначе.
MANIFEST_NAME = ".gowiki-manifest.json"


def _shorten(text: str, limit: int = _MAX_TITLE) -> str:
    """Короткий заголовок из длинного текста — по границе слова."""
    text = " ".join((text or "").split())
    if len(text) <= limit:
        return text
    cut = text[:limit].rsplit(" ", 1)[0]
    return (cut or text[:limit]).rstrip(" ,.;:") + "…"


@dataclass
class Page:
    kind: str
    slug: str
    frontmatter: dict
    body: str = ""

    @property
    def node_id(self) -> str:
        return f"{self.kind}/{self.slug}"


@dataclass
class WikiBuilder:
    """Накапливает страницы и связи, потом пишет их разом."""
    pages: dict[str, Page] = field(default_factory=dict)
    edges: list[dict] = field(default_factory=list)
    rejected_edges: list[str] = field(default_factory=list)
    removed_pages: list[str] = field(default_factory=list)
    _edge_keys: set[tuple[str, str, str]] = field(default_factory=set)

    def add_page(self, kind: str, slug: str, frontmatter: dict, body: str = "",
                 distinct: bool = False) -> str:
        """Создать страницу или вернуть уже созданную с тем же слагом.

        ``distinct=True`` означает «это заведомо отдельная сущность»: при
        совпадении слага будет заведён новый с числовым суффиксом, а не
        произойдёт слияние.

        Слияние по слагу нужно там, где одна сущность встречается много раз
        (процесс из разных отчётов). Но слаг отбрасывает стоп-слова, поэтому
        разные названия иногда дают один слаг: «Process Mining» и «IT Process
        Mining», «Зацикленность» и «Зацикленность „в себя“». Для справочника,
        где каждая запись самостоятельна, такое слияние молча теряет термин.
        """
        node_id = f"{kind}/{slug}"
        existing = self.pages.get(node_id)

        if existing is not None and distinct:
            for suffix in range(2, 100):
                candidate = f"{kind}/{slug}-{suffix}"
                if candidate not in self.pages:
                    slug, node_id, existing = f"{slug}-{suffix}", candidate, None
                    frontmatter = {**frontmatter, "slug": slug}
                    break

        if existing is None:
            self.pages[node_id] = Page(kind, slug, frontmatter, body)
            return node_id

        # Повторная встреча той же сущности — дополняем пустые поля.
        for key, value in frontmatter.items():
            if value and not existing.frontmatter.get(key):
                existing.frontmatter[key] = value
        return node_id

    def add_edge(self, from_id: str, to_id: str, edge_type: str,
                 evidence: str = "") -> None:
        """Добавить связь, проверив её по схеме."""
        if edge_type not in VALID_EDGE_TYPES:
            self.rejected_edges.append(f"неизвестный тип связи {edge_type!r}")
            return
        from_kind, to_kind = from_id.split("/")[0], to_id.split("/")[0]
        if not edge_endpoint_matches(edge_type, from_kind, to_kind):
            self.rejected_edges.append(
                f"{edge_type}: недопустимые концы {from_kind} -> {to_kind}")
            return

        key = (from_id, to_id, edge_type)
        if key in self._edge_keys:
            return
        self._edge_keys.add(key)
        self.edges.append({
            "from": from_id,
            "to": to_id,
            "type": edge_type,
            "evidence": evidence,
            "date": date.today().isoformat(),
        })

    # -- обратные ссылки ---------------------------------------------------

    def add_backlinks(self) -> None:
        """Дописать на страницы-цели списки ссылающихся сущностей.

        Этого требует контракт xref.yaml, но дело не только в нём: именно
        такой список отвечает на вопрос «какие проверки были у процесса X»
        при открытии страницы — без обхода графа и без Obsidian.
        """
        # (тип связи, на какой стороне писать секцию, заголовок секции).
        # Сторона важна: список исследований нужен на странице процесса
        # (сторона «to»), а список находок — на странице исследования
        # (сторона «from»), потому что связь reveals идёт от исследования.
        sections: list[tuple[str, str, str]] = [
            ("investigates",     "to",   "Исследования"),
            ("affects",          "to",   "Находки"),
            ("belongs_to",       "to",   "Документы"),
            ("uses_tool",        "to",   "Где применялся"),
            ("uses_data_source", "to",   "Где использовался"),
            ("reveals",          "from", "Находки"),
            ("contains",         "from", "Исследования"),
            ("defines",          "from", "Определяет"),
            ("describes",        "from", "Определяет"),
        ]

        grouped: dict[tuple[str, str], list[str]] = {}
        for edge in self.edges:
            for edge_type, side, section in sections:
                if edge["type"] != edge_type:
                    continue
                owner, other = ((edge["from"], edge["to"]) if side == "from"
                                else (edge["to"], edge["from"]))
                if owner in self.pages:
                    grouped.setdefault((owner, section), []).append(other)

        for (node_id, section), linked in grouped.items():
            page = self.pages[node_id]
            if f"## {section}" in page.body:
                continue
            links = "\n".join(
                f"- [[{node.split('/', 1)[1]}]]" for node in dict.fromkeys(linked))
            page.body = f"{page.body.rstrip()}\n\n## {section}\n\n{links}\n"

    # -- запись на диск ----------------------------------------------------

    def _stale_pages(self, wiki_root: Path, generated: set[str]) -> list[str]:
        """Страницы прошлого прогона, которых больше нет среди созданных.

        Список берётся из манифеста, а не из содержимого папки: удалять можно
        только то, что инструмент сам и создал. Страницу, добавленную руками,
        сборка не тронет — иначе очистка уносила бы чужую работу.
        """
        manifest_path = wiki_root / MANIFEST_NAME
        if not manifest_path.exists():
            return []
        try:
            previous = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return []
        return sorted(set(previous.get("pages", [])) - generated)

    def write(self, wiki_root: Path, dry_run: bool = False,
              clean: bool = False) -> dict:
        counts: dict[str, int] = {}
        generated = {f"{p.kind}/{p.slug}.md" for p in self.pages.values()}

        removed: list[str] = []
        if clean:
            for relative in self._stale_pages(wiki_root, generated):
                target = wiki_root / relative
                if target.is_file():
                    removed.append(relative)
                    if not dry_run:
                        target.unlink()

        for page in self.pages.values():
            counts[page.kind] = counts.get(page.kind, 0) + 1
            if dry_run:
                continue
            target = wiki_root / page.kind
            target.mkdir(parents=True, exist_ok=True)
            frontmatter = yaml.dump(page.frontmatter, allow_unicode=True,
                                    default_flow_style=False, sort_keys=False).strip()
            (target / f"{page.slug}.md").write_text(
                f"---\n{frontmatter}\n---\n\n{page.body.strip()}\n", encoding="utf-8")

        if not dry_run:
            graph = wiki_root / "graph"
            graph.mkdir(parents=True, exist_ok=True)
            with (graph / "edges.jsonl").open("w", encoding="utf-8") as fh:
                for edge in self.edges:
                    fh.write(json.dumps(edge, ensure_ascii=False) + "\n")

            (wiki_root / MANIFEST_NAME).write_text(
                json.dumps({"pages": sorted(generated)},
                           ensure_ascii=False, indent=2),
                encoding="utf-8",
            )

        counts["edges"] = len(self.edges)
        counts["removed"] = len(removed)
        self.removed_pages = removed
        return counts


# ---------------------------------------------------------------------------
# Преобразование разобранного документа в сущности
# ---------------------------------------------------------------------------

def _process_page(builder: WikiBuilder, code: str, kind: str,
                  title: str = "", description: str = "") -> str:
    slug = textutil.slugify(code)
    return builder.add_page(
        "processes", slug,
        {
            "title": title or code,
            "slug": slug,
            "code": code,
            "kind": kind,
            "tags": [],
        },
        f"## Описание\n\n{description}\n" if description else "## Описание\n",
    )


def _topic_page(builder: WikiBuilder, topic: str) -> str | None:
    if not topic:
        return None
    slug = textutil.slugify(topic)
    if not slug or slug == "untitled":
        return None
    # Секцию «## Документы» дописывает add_backlinks — заранее её создавать
    # нельзя, иначе заголовок продублируется.
    return builder.add_page(
        "topics", slug,
        {"title": topic, "slug": slug, "tags": []},
        "",
    )


def _data_source_page(builder: WikiBuilder, value: str, kind: str) -> str:
    title = _shorten(value, 70)
    # Слаг считается от нормализованного ключа, а не от названия: страницы
    # объединяются между исследованиями, а не только внутри одного блока.
    slug = textutil.slugify(_normalize_key(title))
    return builder.add_page(
        "data_sources", slug,
        {
            "title": title,
            "slug": slug,
            "kind": kind,
            "tags": [],
        },
        f"## Описание\n\n{value}\n",
    )


def _tool_page(builder: WikiBuilder, name: str, kind: str) -> str:
    slug = textutil.slugify(name)
    return builder.add_page(
        "tools", slug,
        {"title": name, "slug": slug, "kind": kind, "aliases": [], "tags": []},
        "## Описание\n",
    )


def _finding_pages(builder: WikiBuilder, block, study_id: str,
                   process_id: str | None, study_slug: str) -> list[str]:
    """Создать страницы находок из поля «Типы отклонений»."""
    text = (block.deviations or "").strip()
    if not text or len(text) < 15:
        return []

    slug = f"{study_slug}-otklonenie"
    frontmatter = {
        "title": _shorten(text),
        "slug": slug,
        "study": study_slug,
        "tags": [],
    }
    if process_id:
        frontmatter["process"] = process_id.split("/", 1)[1]
    frontmatter["inefficiency_types"] = []

    node = builder.add_page("findings", slug, frontmatter,
                            f"## Описание\n\n{text}\n")
    builder.add_edge(study_id, node, "reveals")
    if process_id:
        builder.add_edge(node, process_id, "affects")
    return [node]


def _extract_redesign(builder: WikiBuilder, text: str, doc_slug: str) -> None:
    """Поднять из текста документа перечень признаков/критериев редизайна.

    Тот же список из девяти пунктов лежит и в FAQ, и в методологическом
    doc_101. Оба запроса Марии — «критерии неэффективности» и «признаки
    редизайна» — упираются в него, поэтому он должен подняться из любого
    документа, где встречается, а не только из FAQ.
    """
    try:
        from gowiki.tools.faq_import import add_redesign_types, extract_redesign_list
    except ImportError:
        from faq_import import add_redesign_types, extract_redesign_list  # type: ignore
    items = extract_redesign_list(text)
    if items:
        add_redesign_types(builder, items, doc_slug)


def build(docs: list, builder: WikiBuilder | None = None) -> WikiBuilder:
    """Собрать страницы и связи из разобранных документов."""
    builder = builder or WikiBuilder()

    for doc in docs:
        doc_slug = textutil.slugify(f"{doc.number or ''} {doc.title}") or f"doc-{doc.number}"
        topic_id = _topic_page(builder, doc.topic)

        doc_frontmatter = {
            "title": _shorten(doc.title, 120),
            "slug": doc_slug,
            "doc_kind": doc.doc_kind,
            "source_file": doc.source_file,
            "tags": [],
            "date_added": date.today().isoformat(),
        }
        if topic_id:
            doc_frontmatter["topic"] = topic_id.split("/", 1)[1]
        doc_id = builder.add_page("documents", doc_slug, doc_frontmatter,
                                  "## Описание\n")
        if topic_id:
            builder.add_edge(doc_id, topic_id, "belongs_to")

        # Перечень признаков/критериев редизайна встречается и в
        # методологических документах (doc_101), не только в FAQ. Поднимаем
        # его из полного текста документа, где бы он ни лежал.
        if doc.raw_text:
            _extract_redesign(builder, doc.raw_text, doc_slug)

        # Процессы и клиентские пути, упомянутые документом, существуют как
        # сущности даже если отдельного блока-исследования по ним нет.
        for code in doc.process_codes:
            _process_page(builder, code, "process")
        for code in doc.customer_journey_codes:
            _process_page(builder, code, "customer_journey")

        for index, block in enumerate(doc.blocks, start=1):
            if not block.is_usable:
                continue

            marker = doc.km_codes[0] if doc.km_codes else f"doc-{doc.number}"
            study_slug = textutil.slugify(
                f"{marker} {block.process_code or index}") or f"study-{doc.number}-{index}"

            process_id = None
            if block.process_code:
                process_id = _process_page(
                    builder, block.process_code, "process",
                    title=block.process_title or block.process_code,
                    description=block.process_description,
                )
            if block.customer_journey_code:
                journey_id = _process_page(
                    builder, block.customer_journey_code, "customer_journey")
            else:
                journey_id = None

            study_frontmatter = {
                "title": _shorten(
                    f"{block.process_code or 'Исследование'} — {doc.title}", 110),
                "slug": study_slug,
                "process": process_id.split("/", 1)[1] if process_id else "",
                "source_document": doc_slug,
                "km_code": marker if doc.km_codes else "",
                "period": block.period,
                "data_description": _shorten(block.data_description, 300),
                "data_quality": _shorten(block.data_quality, 300),
                "activities": [a.strip() for a in re.split(r"[;\n]", block.activities)
                               if a.strip()][:20],
                "dashboard_url": block.dashboard,
                "tags": [],
                "date_added": date.today().isoformat(),
            }
            study_frontmatter = {k: v for k, v in study_frontmatter.items() if v != ""}
            study_id = builder.add_page(
                "studies", study_slug, study_frontmatter,
                f"## Данные\n\n{block.data_description}\n\n"
                f"## Оценка качества данных\n\n{block.data_quality}\n",
            )

            builder.add_edge(doc_id, study_id, "contains")
            if process_id:
                builder.add_edge(study_id, process_id, "investigates")
            if journey_id:
                builder.add_edge(study_id, journey_id, "investigates")

            for name, source_kind in data_sources_of_block(
                    block.systems, block.replicas, block.other_sources):
                builder.add_edge(
                    study_id, _data_source_page(builder, name, source_kind),
                    "uses_data_source")

            for name, kind in tools_of_block(block.tools):
                builder.add_edge(study_id, _tool_page(builder, name, kind), "uses_tool")

            _finding_pages(builder, block, study_id, process_id, study_slug)

    builder.add_backlinks()
    return builder


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main() -> int:
    parser = argparse.ArgumentParser(
        description="Запись разобранных отчётов ЦК PM в вики и граф.")
    parser.add_argument("src", help="папка с .md документами базы знаний")
    parser.add_argument("--wiki", default="wiki", help="папка вики (по умолчанию: wiki)")
    parser.add_argument("--glossary",
                        help="путь к Глоссарий.md — импортировать в ту же вики")
    parser.add_argument("--faq",
                        help="путь к FAQ.md — регламенты и признаки редизайна")
    parser.add_argument("--clean", action="store_true",
                        help="удалить страницы прошлого прогона, которых больше нет "
                             "(созданные вручную не трогаются)")
    parser.add_argument("--dry-run", action="store_true",
                        help="показать, что будет создано, ничего не записывая")
    parser.add_argument("--keep-checkpoints", action="store_true",
                        help="не пропускать дубли *-checkpoint.md")
    args = parser.parse_args()

    src = Path(args.src)
    if not src.is_dir():
        print(f"ОШИБКА: папка не найдена: {src}", file=sys.stderr)
        return 1

    docs = report_parser.parse_directory(
        src, skip_checkpoints=not args.keep_checkpoints)
    builder = build(docs)

    # Глоссарий добавляется в ту же сборку: если импортировать его отдельной
    # командой, её запись перезапишет edges.jsonl и связи отчётов пропадут.
    glossary_counts: dict[str, int] = {}
    if args.glossary:
        glossary_path = Path(args.glossary)
        if not glossary_path.is_file():
            print(f"ОШИБКА: глоссарий не найден: {glossary_path}", file=sys.stderr)
            return 1
        try:
            from gowiki.tools.glossary_import import import_glossary
        except ImportError:
            from glossary_import import import_glossary  # type: ignore
        glossary_counts = import_glossary(glossary_path, builder)

    faq_counts: dict[str, int] = {}
    if args.faq:
        faq_path = Path(args.faq)
        if not faq_path.is_file():
            print(f"ОШИБКА: FAQ не найден: {faq_path}", file=sys.stderr)
            return 1
        try:
            from gowiki.tools.faq_import import import_faq
        except ImportError:
            from faq_import import import_faq  # type: ignore
        faq_counts = import_faq(faq_path, builder)

    if args.glossary or args.faq:
        # Обратные ссылки пересобираем: build() строил их до того, как
        # появились связи справочников, и без повтора их страницы остались бы
        # без списка того, что они определяют.
        builder.add_backlinks()

    wiki_root = Path(args.wiki)
    counts = builder.write(wiki_root, dry_run=args.dry_run, clean=args.clean)

    print(f"Документов разобрано: {len(docs)}")
    if glossary_counts:
        print(f"Записей глоссария:    {sum(glossary_counts.values())}")
    if faq_counts:
        print(f"Регламентов из FAQ:   {faq_counts['procedures']}"
              f" (+{faq_counts['inefficiency_types']} признаков редизайна)")
    print()
    print("Создано страниц:")
    for kind in ENTITY_DIRS:
        if counts.get(kind):
            print(f"  {kind:20} {counts[kind]}")
    print()
    print(f"Связей: {counts['edges']}")

    if counts.get("removed"):
        print()
        print(f"Удалено устаревших страниц: {counts['removed']}")
        for relative in builder.removed_pages[:10]:
            print(f"  {relative}")
        if len(builder.removed_pages) > 10:
            print(f"  … и ещё {len(builder.removed_pages) - 10}")
    elif args.clean:
        print()
        print("Устаревших страниц нет.")

    from collections import Counter

    if builder.rejected_edges:
        print()
        print(f"Отклонено связей: {len(builder.rejected_edges)}")
        for reason, count in Counter(builder.rejected_edges).most_common(5):
            print(f"  {count:4}  {reason}")

    if DROPPED_TOOL_VALUES:
        print()
        print(f"Не опознано как инструмент: {len(DROPPED_TOOL_VALUES)} значений")
        print("  (если среди них есть настоящий инструмент — добавь его"
              " в TOOL_CANONICAL)")
        for value, count in Counter(DROPPED_TOOL_VALUES).most_common(8):
            print(f"  {count:4}  {value[:70]}")

    if DROPPED_SOURCE_VALUES:
        print()
        print(f"Не опознано как источник данных: {len(DROPPED_SOURCE_VALUES)} значений")
        for value, count in Counter(DROPPED_SOURCE_VALUES).most_common(6):
            print(f"  {count:4}  {value[:70]}")

    if args.dry_run:
        print()
        print("--dry-run: ничего не записано.")
    else:
        print()
        print(f"Вики: {wiki_root.resolve()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

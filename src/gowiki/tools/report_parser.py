#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Разбор документов базы знаний ЦК PM в сущности вики.

Зачем детерминированный разбор, а не LLM
----------------------------------------
Отчёты о PM-исследованиях (119 из 175 документов базы) написаны по жёсткой
форме: разделы «1. Процесс/КП», «2. Источники данных», «3. Данные»,
«4. Исследование» и фиксированный набор полей внутри. Значения лежат в
конкретных графах, поэтому их можно прочитать, а не угадывать.

Это даёт три вещи, которых от модели не добиться:

* Корректную нарезку. В одном файле бывает несколько отчётов — они разделены
  заголовками «## Блок по процессу <код>». Резать по этим границам безопасно,
  в отличие от разбиения на куски фиксированного размера, где легко разорвать
  раздел и потерять связь «отклонение → процесс».
* Одинаковые названия. Модель напишет «Платформа PM от Сбер», «Платформа
  Process Mining от Сбера» и «SberPM» для одного инструмента, и граф
  рассыплется на три несвязанных узла.
* Воспроизводимость. Для внутреннего аудита «так решила модель» — плохой
  аргумент; разбор формы можно перепроверить.

Модель остаётся нужна на том, что разбором не берётся: классификация текста
находки по типам неэффективностей и разбор 56 свободных документов.

Использование
-------------
    python report_parser.py <папка_с_документами> --report
    python report_parser.py <папка_с_документами> --json out.json
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass, field, asdict
from pathlib import Path

# ---------------------------------------------------------------------------
# Разбор имени файла
# ---------------------------------------------------------------------------

# doc_72_Экспертиза_PM_Процессы_KM_99_10001_П1004_П1005.md
#   номер: 72
#   раздел базы: Экспертиза PM       -> doc_kind
#   узел онтологии: Процессы         -> topic
#   проверка: КМ-99-10001
#   процессы: П1004, П1005
#
# Разделы упорядочены по длине: «Матрица_PM_компетенций» должна проверяться
# раньше, чем «Матрица_PM», иначе останется хвост.
CATEGORY_TO_DOC_KIND: dict[str, str] = {
    "Практические_кейсы_применения_PM": "study_report",
    "Организационная_информация":       "org_info",
    "Матрица_PM_компетенций":           "training",
    "Методологии_и_инструкции":         "methodology",
    "Анализ_мирового_опыта":            "world_experience",
    "Описание_инструментов":            "tool_description",
    "Реализация_и_кейсы":               "study_report",
    "Разработка_DQA":                   "tool_description",
    "Мировой_опыт":                     "world_experience",
    "Экспертиза_PM":                    "study_report",
    "Матрица_PM":                       "training",
    "Школа_PM":                         "training",
}

# Границу слова здесь использовать нельзя: в имени файла код идёт после
# подчёркивания («..._П1002.md»), а «_» и «П» — оба словесные символы, границы
# между ними нет, и \b не срабатывает. Поэтому явно перечисляем, чего перед
# кодом быть не должно.
#
# «КП» проверяется раньше «П» — иначе от «КП00111» осталось бы «П00471».
_PROCESS_REF_RE = re.compile(
    r"(?<![А-Яа-яЁёA-Za-z0-9])(?P<prefix>КП|П)\s?(?P<digits>\d{2,6})(?!\d)",
    re.IGNORECASE,
)
_KM_IN_NAME_RE = re.compile(r"KM[_-](\d{2})[_-](\d{4,6})", re.IGNORECASE)
# Запрещать подчёркивание перед номером нельзя: в имени файла номер проверки
# идёт именно после него («..._Процессы_99_10004_П1002»). Иначе номер остаётся
# в названии узла онтологии, и вместо одного узла «Процессы» получается сотня
# вида «Процессы 99 40153».
_PLAIN_KM_RE = re.compile(r"(?<!\d)(\d{2})[_-](\d{5})(?!\d)")


def _clean_topic(text: str) -> str:
    """Убрать из хвоста имени файла коды и служебные подчёркивания."""
    text = _PROCESS_REF_RE.sub(" ", text)
    text = _KM_IN_NAME_RE.sub(" ", text)
    text = _PLAIN_KM_RE.sub(" ", text)
    text = re.sub(r"[-_]+", " ", text)
    text = re.sub(r"\bБН\b", " ", text)
    return " ".join(text.split()).strip()


def parse_filename(name: str) -> dict:
    """Разобрать имя файла на номер, раздел, узел онтологии и коды."""
    stem = re.sub(r"\.md$", "", name)
    stem = re.sub(r"-checkpoint$", "", stem)

    number = None
    m = re.match(r"doc[_-](\d+)[_-](.*)$", stem, re.IGNORECASE)
    rest = stem
    if m:
        number = int(m.group(1))
        rest = m.group(2)

    doc_kind = "study_report"
    category = ""
    for prefix in sorted(CATEGORY_TO_DOC_KIND, key=len, reverse=True):
        if rest.startswith(prefix):
            category = prefix.replace("_", " ")
            doc_kind = CATEGORY_TO_DOC_KIND[prefix]
            rest = rest[len(prefix):]
            break

    km_codes = [f"КМ-{a}-{b}" for a, b in _KM_IN_NAME_RE.findall(rest)]
    if not km_codes:
        km_codes = [f"КМ-{a}-{b}" for a, b in _PLAIN_KM_RE.findall(rest)]

    refs = extract_process_refs(rest)

    return {
        "number": number,
        "category": category,
        "doc_kind": doc_kind,
        "topic": _clean_topic(rest),
        "km_codes": km_codes,
        "process_codes": _codes_of_kind(refs, "process"),
        "customer_journey_codes": _codes_of_kind(refs, "customer_journey"),
    }


def extract_process_refs(text: str) -> list[tuple[str, str]]:
    """Достать ссылки на процессы и клиентские пути -> [(код, вид), ...].

    П — бизнес-процесс, КП — клиентский путь. Это разные сущности, и в
    отчётах они встречаются вместе («П1008/КП00111»), а не как альтернативы:
    исследование покрывает процесс и связанный с ним клиентский путь.

    Ведущие нули сохраняются. У клиентских путей они всегда значимы
    (КП00222), а про равенство П00777 и П777 у нас нет подтверждения —
    склеивать разные коды на догадке нельзя.
    """
    refs: list[tuple[str, str]] = []
    for match in _PROCESS_REF_RE.finditer(text or ""):
        prefix = match.group("prefix").upper()
        kind = "customer_journey" if prefix.startswith("К") else "process"
        ref = (f"{prefix}{match.group('digits')}", kind)
        if ref not in refs:
            refs.append(ref)
    return refs


def _codes_of_kind(refs: list[tuple[str, str]], kind: str) -> list[str]:
    return [code for code, k in refs if k == kind]


# ---------------------------------------------------------------------------
# Разбор тела документа
# ---------------------------------------------------------------------------

_BLOCK_RE = re.compile(r"^#{1,4}\s*Блок по процессу\s*(.*)$", re.MULTILINE)
_FIELD_RE = re.compile(r"^\s*[-*]?\s*\*\*(?P<name>[^*]{2,80}?)\*\*\s*:?\s*(?P<value>.*)$")
_HEADING_TEXT_RE = re.compile(r"^#{1,6}\s*(?P<text>.+?)\s*#*\s*$")
_TABLE_ROW_RE = re.compile(r"^\|(?P<cells>.+)\|\s*$")

# Синонимы полей. Порядок внутри списка не важен, но при поиске совпадения
# сначала пробуются более длинные названия: «Код процесса/КП» не должен
# опознаваться как «Код».
FIELD_ALIASES: dict[str, list[str]] = {
    "process_code":        ["код процесса/клиентского пути (кп)", "код процесса/кп",
                            "код процесса", "код кп"],
    "process_title":       ["название процесса/кп", "наименование процесса/кп",
                            "название процесса"],
    "process_description": ["описание процесса/кп", "описание процесса",
                            "описание кп"],
    "data_description":    ["описание данных"],
    "data_quality":        ["оценка качества данных лога", "оценка качества данных"],
    "period":              ["период исследования", "период"],
    "activities":          ["этапы (операции)", "этапы процесса", "этапы", "операции"],
    "instances":           ["экземпляры", "экземпляр процесса", "экземпляр"],
    "tools":               ["инструменты"],
    "code_url":            ["код"],
    "dashboard":           ["дашборды исследований", "дашборд исследования", "дашборд"],
    "deviations":          ["типы отклонений", "типы отклонений и неэффективностей"],
}

_ALIAS_TO_FIELD: list[tuple[str, str]] = sorted(
    ((alias, fname) for fname, aliases in FIELD_ALIASES.items() for alias in aliases),
    key=lambda pair: len(pair[0]),
    reverse=True,
)

# Ключевые слова первой графы таблицы «2. Источники данных».
_SOURCE_KINDS = [("реплик", "replica"), ("ас", "system"), ("другое", "other")]

_EMPTY_VALUES = {"", "-", "—", "–", "нет", "отсутствует", "отсутствуют", "н/д", "не применимо"}


def _normalize_field_name(name: str) -> str:
    return " ".join(name.replace("ё", "е").lower().split()).strip(" :.")


def _match_field(name: str) -> str | None:
    normalized = _normalize_field_name(name)
    for alias, fname in _ALIAS_TO_FIELD:
        if normalized == alias:
            return fname
    for alias, fname in _ALIAS_TO_FIELD:
        if normalized.startswith(alias):
            return fname
    return None


def _is_empty(value: str) -> bool:
    return _normalize_field_name(value) in _EMPTY_VALUES


def _clean_value(text: str) -> str:
    """Привести значение поля к однострочному виду."""
    text = re.sub(r"<br\s*/?>", " ", text, flags=re.IGNORECASE)
    text = re.sub(r"\[([^\]]*)\]\(([^)]*)\)", r"\1 \2", text)   # markdown-ссылки
    text = re.sub(r"\*\*|__", "", text)
    return " ".join(text.split()).strip()


def iter_labeled_values(text: str):
    """Пройти по документу, выдавая пары (подпись, значение).

    В базе уживаются два шаблона отчёта, и подпись поля оформлена по-разному:

        «Практические кейсы»:  - **Код процесса/КП**: П1002
        «Экспертиза PM»:       ### Код процесса/КП
                               П1002

    Оба разбираются здесь одинаково: подписью считается либо жирный текст
    перед двоеточием, либо заголовок. Значение тянется до следующей подписи,
    следующего заголовка или горизонтальной черты.
    """
    label: str | None = None
    buffer: list[str] = []

    def flush():
        if label is not None:
            return label, "\n".join(buffer)
        return None

    for line in text.splitlines():
        field_match = _FIELD_RE.match(line)
        heading_match = _HEADING_TEXT_RE.match(line)

        if field_match and "**" in line:
            pending = flush()
            if pending:
                yield pending
            label = field_match.group("name")
            buffer = [field_match.group("value")]
            continue

        if heading_match:
            pending = flush()
            if pending:
                yield pending
            label = heading_match.group("text")
            buffer = []
            continue

        if line.strip() in {"---", "***", "___"}:
            pending = flush()
            if pending:
                yield pending
            label, buffer = None, []
            continue

        if label is not None:
            buffer.append(line)

    pending = flush()
    if pending:
        yield pending


def extract_fields(text: str) -> dict[str, str]:
    """Собрать значения полей отчёта в оба поддерживаемых шаблона."""
    fields: dict[str, str] = {}
    for label, raw in iter_labeled_values(text):
        fname = _match_field(label)
        if not fname:
            continue
        value = _clean_value(raw)
        if value and not fields.get(fname):
            fields[fname] = value
    return fields


def _source_kind(label: str) -> str | None:
    """Сопоставить подпись графы источника с видом сущности."""
    normalized = _normalize_field_name(label)
    if normalized.startswith("реплик"):
        return "replica"
    if normalized in {"ас", "автоматизированная система", "ас (система)"}:
        return "system"
    if normalized.startswith("друго"):
        return "other"
    return None


def extract_data_sources(text: str) -> list[tuple[str, str]]:
    """Разобрать раздел «Источники данных» -> [(вид, значение), ...].

    Вид: system (АС) | replica (реплика/витрина) | other.
    В «Практических кейсах» источники лежат таблицей, в «Экспертизе PM» —
    заголовками; поддерживаются оба варианта.
    """
    sources: list[tuple[str, str]] = []

    for line in text.splitlines():
        match = _TABLE_ROW_RE.match(line.strip())
        if not match:
            continue
        cells = [c.strip() for c in match.group("cells").split("|")]
        if len(cells) < 3 or set(cells[0]) <= set("-: "):
            continue
        kind = _source_kind(cells[1])
        value = _clean_value(cells[2])
        if kind and value and not _is_empty(value):
            sources.append((kind, value))

    for label, raw in iter_labeled_values(text):
        kind = _source_kind(label)
        value = _clean_value(raw)
        if kind and value and not _is_empty(value):
            sources.append((kind, value))

    seen: set[tuple[str, str]] = set()
    unique: list[tuple[str, str]] = []
    for item in sources:
        if item not in seen:
            seen.add(item)
            unique.append(item)
    return unique


def split_tool_list(value: str) -> list[str]:
    """Разбить перечисление инструментов на отдельные названия.

    «Платформа Process Mining от Сбер, python код для проверки данных»
        -> ['Платформа Process Mining от Сбер', 'python код для проверки данных']
    """
    if not value or _is_empty(value):
        return []
    parts = re.split(r"[;,]| и (?=[А-ЯA-Z])", value)
    return [p.strip(" .") for p in parts if p.strip(" .") and not _is_empty(p)]


# ---------------------------------------------------------------------------
# Структуры
# ---------------------------------------------------------------------------

@dataclass
class StudyBlock:
    """Один отчёт об исследовании одного процесса.

    Клиентский путь (КП) фиксируется отдельно: в отчёте он указывается вместе
    с процессом, но это самостоятельная сущность со своей нумерацией.
    """
    process_code: str = ""
    customer_journey_code: str = ""
    process_title: str = ""
    process_description: str = ""
    systems: list[str] = field(default_factory=list)
    replicas: list[str] = field(default_factory=list)
    other_sources: list[str] = field(default_factory=list)
    data_description: str = ""
    data_quality: str = ""
    period: str = ""
    activities: str = ""
    tools: list[str] = field(default_factory=list)
    dashboard: str = ""
    code_url: str = ""
    deviations: str = ""

    @property
    def is_usable(self) -> bool:
        """Блок пригоден, если известен процесс и есть хоть какое-то содержание."""
        return bool(self.process_code) and bool(
            self.deviations or self.data_description or self.tools
        )


@dataclass
class ParsedDocument:
    source_file: str = ""
    number: int | None = None
    category: str = ""
    doc_kind: str = "study_report"
    topic: str = ""
    title: str = ""
    km_codes: list[str] = field(default_factory=list)
    process_codes: list[str] = field(default_factory=list)
    customer_journey_codes: list[str] = field(default_factory=list)
    blocks: list[StudyBlock] = field(default_factory=list)
    raw_text: str = ""


# ---------------------------------------------------------------------------
# Сборка
# ---------------------------------------------------------------------------

def _document_title(text: str, fallback: str) -> str:
    for line in text.splitlines():
        if line.startswith("# "):
            return _clean_value(line[2:])
    return fallback


def _split_blocks(text: str) -> list[tuple[str, str]]:
    """Нарезать документ по «## Блок по процессу <код>».

    Возвращает [(заголовок_блока, текст_блока)]. Если разметки блоков нет,
    документ считается одним блоком.
    """
    matches = list(_BLOCK_RE.finditer(text))
    if not matches:
        return [("", text)]

    blocks: list[tuple[str, str]] = []
    for i, match in enumerate(matches):
        start = match.end()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        blocks.append((match.group(1).strip(), text[start:end]))
    return blocks


def _build_block(header: str, body: str, fallback_code: str) -> StudyBlock:
    fields = extract_fields(body)
    sources = extract_data_sources(body)

    # Код ищем по убыванию надёжности: поле блока, его заголовок, имя файла.
    code = ""
    journey = ""
    for candidate in (fields.get("process_code", ""), header, fallback_code):
        refs = extract_process_refs(candidate)
        if not code:
            processes = _codes_of_kind(refs, "process")
            code = processes[0] if processes else ""
        if not journey:
            journeys = _codes_of_kind(refs, "customer_journey")
            journey = journeys[0] if journeys else ""
        if code and journey:
            break

    return StudyBlock(
        process_code=code,
        customer_journey_code=journey,
        process_title=fields.get("process_title", ""),
        process_description=fields.get("process_description", ""),
        systems=[v for k, v in sources if k == "system"],
        replicas=[v for k, v in sources if k == "replica"],
        other_sources=[v for k, v in sources if k == "other"],
        data_description=fields.get("data_description", ""),
        data_quality=fields.get("data_quality", ""),
        period=fields.get("period", ""),
        activities=fields.get("activities", ""),
        tools=split_tool_list(fields.get("tools", "")),
        dashboard=fields.get("dashboard", ""),
        code_url=fields.get("code_url", ""),
        deviations=fields.get("deviations", ""),
    )


def parse_document(path: Path) -> ParsedDocument:
    """Разобрать один документ базы знаний."""
    text = path.read_text(encoding="utf-8", errors="replace")
    meta = parse_filename(path.name)

    doc = ParsedDocument(
        source_file=path.name,
        number=meta["number"],
        category=meta["category"],
        doc_kind=meta["doc_kind"],
        topic=meta["topic"],
        title=_document_title(text, meta["topic"] or path.stem),
        km_codes=meta["km_codes"],
        process_codes=list(meta["process_codes"]),
        customer_journey_codes=list(meta["customer_journey_codes"]),
        raw_text=text,
    )

    # Разбор блоков имеет смысл только для отчётов: у справочных документов
    # (методологии, описания инструментов, обучение) этой формы нет.
    if doc.doc_kind != "study_report":
        return doc

    raw_blocks = _split_blocks(text)
    name_codes = meta["process_codes"]

    # Код процесса ищется в самом блоке (заголовок и поле «Код процесса/КП»).
    # Если его там нет, берём из имени файла: когда число блоков совпадает с
    # числом кодов в имени, коды раскладываются по блокам по порядку —
    # документ и назван по порядку описанных в нём процессов.
    positional = len(name_codes) == len(raw_blocks)

    for index, (header, body) in enumerate(raw_blocks):
        if positional:
            fallback = name_codes[index]
        else:
            fallback = name_codes[0] if len(name_codes) == 1 else ""
        block = _build_block(header, body, fallback)
        if block.process_code or block.deviations or block.tools:
            doc.blocks.append(block)

    # Коды, найденные внутри документа, дополняют найденные в имени файла.
    # Клиентские пути в именах файлов не встречаются вовсе — только в тексте.
    for block in doc.blocks:
        if block.process_code and block.process_code not in doc.process_codes:
            doc.process_codes.append(block.process_code)
        if (block.customer_journey_code
                and block.customer_journey_code not in doc.customer_journey_codes):
            doc.customer_journey_codes.append(block.customer_journey_code)

    return doc


def parse_directory(src: Path, skip_checkpoints: bool = True) -> list[ParsedDocument]:
    """Разобрать все .md документы папки."""
    docs: list[ParsedDocument] = []
    for path in sorted(src.rglob("*.md")):
        if skip_checkpoints and path.stem.endswith("-checkpoint"):
            continue
        docs.append(parse_document(path))
    return docs


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _report(docs: list[ParsedDocument]) -> None:
    from collections import Counter

    reports = [d for d in docs if d.doc_kind == "study_report"]
    blocks = [b for d in reports for b in d.blocks]
    usable = [b for b in blocks if b.is_usable]

    print(f"Документов разобрано: {len(docs)}")
    print()
    print("По разделам базы:")
    for kind, count in Counter(d.doc_kind for d in docs).most_common():
        print(f"  {kind:20} {count}")

    print()
    print(f"Отчётов (документов): {len(reports)}")
    print(f"Блоков-исследований:  {len(blocks)}  (пригодных: {len(usable)})")
    multi = [d for d in reports if len(d.blocks) > 1]
    print(f"Документов с >1 блоком: {len(multi)}"
          f"  (максимум в одном: {max((len(d.blocks) for d in reports), default=0)})")

    # Процессы приходят из двух источников: код внутри блока (точная привязка
    # «исследование → процесс») и коды в имени файла (процесс упоминается
    # документом, но блок под него может быть не размечен).
    from_blocks = {b.process_code for b in blocks if b.process_code}
    from_names = {c for d in docs for c in d.process_codes}
    journeys = {c for d in docs for c in d.customer_journey_codes}
    print()
    print(f"Уникальных процессов (П): {len(from_names)}"
          f"  (привязано к блокам: {len(from_blocks)})")
    if len(from_names) > len(from_blocks):
        print(f"  без своего блока: {len(from_names - from_blocks)}"
              f" — процесс упомянут документом, но отдельного отчёта по нему нет")
    print(f"Клиентских путей (КП): {len(journeys)}"
          f"  {sorted(journeys) if len(journeys) <= 10 else ''}")

    filled = Counter()
    for b in blocks:
        for name in ("process_description", "data_description", "data_quality",
                     "period", "activities", "deviations", "dashboard"):
            if getattr(b, name):
                filled[name] += 1
        if b.tools:
            filled["tools"] += 1
        if b.systems:
            filled["systems"] += 1
        if b.replicas:
            filled["replicas"] += 1

    print()
    print(f"Заполненность полей (из {len(blocks)} блоков):")
    for name, count in filled.most_common():
        share = 100 * count / len(blocks) if blocks else 0
        print(f"  {name:22} {count:4}  {share:5.1f}%")

    tools = Counter(t for b in blocks for t in b.tools)
    print()
    print(f"Инструментов (уникальных строк): {len(tools)}")
    for name, count in tools.most_common(8):
        print(f"  {count:4}  {name[:64]}")

    no_code = [b for b in blocks if not b.process_code]
    if no_code:
        print()
        print(f"ВНИМАНИЕ: блоков без кода процесса — {len(no_code)}")


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Разбор документов базы знаний ЦК PM в сущности вики.")
    parser.add_argument("src", help="папка с .md документами")
    parser.add_argument("--report", action="store_true",
                        help="показать статистику разбора")
    parser.add_argument("--json", dest="json_out",
                        help="выгрузить разобранное в JSON")
    parser.add_argument("--keep-checkpoints", action="store_true",
                        help="не пропускать файлы *-checkpoint.md (дубли Jupyter)")
    args = parser.parse_args()

    src = Path(args.src)
    if not src.is_dir():
        print(f"ОШИБКА: папка не найдена: {src}", file=sys.stderr)
        return 1

    docs = parse_directory(src, skip_checkpoints=not args.keep_checkpoints)

    if args.json_out:
        Path(args.json_out).write_text(
            json.dumps([asdict(d) for d in docs], ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        print(f"JSON: {args.json_out}")

    if args.report or not args.json_out:
        _report(docs)
    return 0


if __name__ == "__main__":
    sys.exit(main())

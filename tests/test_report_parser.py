"""Тесты разбора документов базы знаний ЦК PM.

Фикстуры повторяют оба шаблона, встречающихся в базе:

* «Практические кейсы» — поля жирными подписями внутри нумерованных разделов,
  источники данных таблицей;
* «Экспертиза PM» — те же поля, но оформленные заголовками, источники тоже
  заголовками.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "src" / "gowiki" / "tools"))

from report_parser import (  # noqa: E402
    extract_data_sources,
    extract_fields,
    parse_document,
    parse_filename,
    split_tool_list,
    extract_process_refs,
)


BOLD_TEMPLATE = """# Отчёт о результатах применения методологии исследования

## Блок по процессу П1002

### 1. Процесс/КП:

- **Код процесса/клиентского пути (КП)**: П1002
- **Описание процесса/КП**:

Обработка обращений клиентов по продуктам ДЗО.

---

### 2. Источники данных:

| №   | Источник данных | Значение                                   |
|-----|-----------------|--------------------------------------------|
| 1   | АС              | АС Гамма, Сегмент Дельта                 |
| 2   | Реплика         | Витрины канала Гамма, таблица V_TABLE_B       |
| 3   | Другое          | -                                          |

---

### 3. Данные:

- **Описание данных**: Экземпляр — номер обращения.
- **Оценка качества данных лога**: Лог сформирован согласно требованиям.
- **Период исследования**: с 01.04.2024 по 31.12.2024

---

### 4. Исследование:

- **Инструменты**: Платформа Process Mining от Сбер, python код для проверки данных
- **Код**: [ссылка](https://example.test/repo)
- **Дашборд**: https://example.test/dash
- **Типы отклонений**:

Выявлена зацикленность при выборе классификатора — 59704 случая.

- **Оценка финансового результата**: отсутствует.
"""

HEADING_TEMPLATE = """# Отчёт о результатах применения методологии

## Процесс/КП
### Код процесса/КП
П1001 (КП отсутствует)
### Описание процесса/КП
Условная формулировка описания процесса.

## Источники данных
### АС
АС Альфа, АС Бета
### Реплика
Реплика V_TABLE_A с таблицей заявок
### Другое
Нет

## Данные
### Описание данных
Экземпляр процесса — номер заявки.
### Оценка качества данных лога
Проблем с формированием лога не возникло.

## Исследование
### Инструменты
Платформа Process Mining от Сбер
### Код
-
### Дашборд исследования
https://example.test/dash2
### Типы отклонений
При расчёте лимита не учитывались обязательства по кредитам.
"""


# ---------------------------------------------------------------------------
# Имя файла
# ---------------------------------------------------------------------------

def test_filename_yields_category_topic_and_codes():
    meta = parse_filename("doc_72_Экспертиза_PM_Процессы_KM_99_10001_П1004_П1005.md")
    assert meta["number"] == 72
    assert meta["category"] == "Экспертиза PM"
    assert meta["doc_kind"] == "study_report"
    assert meta["topic"] == "Процессы"
    assert meta["km_codes"] == ["КМ-99-10001"]
    assert meta["process_codes"] == ["П1004", "П1005"]


def test_process_code_after_underscore_is_found():
    """Регресс: \\b между '_' и 'П' не срабатывает — оба символа словесные.

    Из-за этого коды процессов не извлекались из имён файлов вовсе, и почти
    все блоки оставались без привязки к процессу.
    """
    assert extract_process_refs("doc_103_Процессы_99_10004_П1002") == [
        ("П1002", "process")
    ]


def test_process_and_customer_journey_are_different_entities():
    """П — процесс, КП — клиентский путь. Схлопывать их нельзя.

    В отчётах они указываются вместе («П1008/КП00111»): исследование
    покрывает процесс и связанный с ним клиентский путь, это не синонимы.
    """
    assert extract_process_refs("П1008/КП00111") == [
        ("П1008", "process"),
        ("КП00111", "customer_journey"),
    ]


def test_leading_zeros_are_preserved():
    """Нули значимы: КП00222 пишется именно так, а П00777 ≡ П777 не доказано."""
    assert extract_process_refs("КП00222") == [("КП00222", "customer_journey")]
    assert extract_process_refs("_П00777") == [("П00777", "process")]


def test_topic_maps_to_ontology_node():
    meta = parse_filename("doc_100_Описание_инструментов_Поиск_данных__.md")
    assert meta["topic"] == "Поиск данных"
    assert meta["doc_kind"] == "tool_description"


def test_longest_category_wins():
    """«Матрица_PM_компетенций» не должна опознаваться как «Матрица_PM»."""
    meta = parse_filename("doc_2_Матрица_PM_компетенций_Матрица_PM__П1006.md")
    assert meta["category"] == "Матрица PM компетенций"
    assert meta["doc_kind"] == "training"


# ---------------------------------------------------------------------------
# Поля — оба шаблона
# ---------------------------------------------------------------------------

def test_fields_from_bold_template():
    fields = extract_fields(BOLD_TEMPLATE)
    assert fields["process_code"] == "П1002"
    assert fields["period"] == "с 01.04.2024 по 31.12.2024"
    assert "зацикленность" in fields["deviations"]
    assert fields["data_quality"].startswith("Лог сформирован")


def test_fields_from_heading_template():
    fields = extract_fields(HEADING_TEMPLATE)
    assert fields["process_code"].startswith("П1001")
    assert "Условная формулировка" in fields["process_description"]
    assert "лимита" in fields["deviations"]


def test_code_field_does_not_swallow_process_code():
    """«Код процесса/КП» не должен опознаваться как поле «Код»."""
    fields = extract_fields(BOLD_TEMPLATE)
    assert fields["process_code"] == "П1002"
    assert "example.test/repo" in fields["code_url"]


# ---------------------------------------------------------------------------
# Источники данных — оба шаблона
# ---------------------------------------------------------------------------

def test_sources_from_table():
    sources = extract_data_sources(BOLD_TEMPLATE)
    assert ("system", "АС Гамма, Сегмент Дельта") in sources
    assert any(kind == "replica" and "V_TABLE_B" in value for kind, value in sources)
    assert not [v for k, v in sources if k == "other"]  # прочерк не источник


def test_sources_from_headings():
    sources = extract_data_sources(HEADING_TEMPLATE)
    assert ("system", "АС Альфа, АС Бета") in sources
    assert any(kind == "replica" and "V_TABLE_A" in value for kind, value in sources)
    assert not [v for k, v in sources if k == "other"]  # «Нет» не источник


# ---------------------------------------------------------------------------
# Инструменты
# ---------------------------------------------------------------------------

def test_tool_list_is_split():
    tools = split_tool_list("Платформа Process Mining от Сбер, python код, MS EXCEL")
    assert tools == ["Платформа Process Mining от Сбер", "python код", "MS EXCEL"]


def test_empty_tool_value_gives_nothing():
    assert split_tool_list("-") == []
    assert split_tool_list("") == []


# ---------------------------------------------------------------------------
# Документ целиком
# ---------------------------------------------------------------------------

def test_document_is_split_into_blocks(tmp_path: Path):
    """Несколько отчётов в одном файле режутся по «Блок по процессу».

    Это то, из-за чего парсер вообще нужен: резать по границам блоков, а не
    на куски фиксированного размера.
    """
    two_blocks = BOLD_TEMPLATE + "\n\n## Блок по процессу П1003\n\n" + \
        "### 1. Процесс/КП:\n\n- **Код процесса/КП**: П1003\n\n" + \
        "### 4. Исследование:\n\n- **Инструменты**: Платформа Process Mining от Сбер\n" + \
        "- **Типы отклонений**: Нарушена последовательность этапов.\n"
    path = tmp_path / "doc_1_Практические_кейсы_применения_PM_Процессы_П1002_П1003.md"
    path.write_text(two_blocks, encoding="utf-8")

    doc = parse_document(path)
    assert [b.process_code for b in doc.blocks] == ["П1002", "П1003"]
    assert doc.blocks[1].deviations.startswith("Нарушена")


def test_reference_document_has_no_study_blocks(tmp_path: Path):
    """У справочных документов формы отчёта нет — блоки не выдумываем."""
    path = tmp_path / "doc_4_Методологии_и_инструкции_Определение_PM__.md"
    path.write_text("# Что такое Process Mining\n\nДисциплина на стыке...\n",
                    encoding="utf-8")
    doc = parse_document(path)
    assert doc.doc_kind == "methodology"
    assert doc.blocks == []


def test_full_block_round_trip(tmp_path: Path):
    path = tmp_path / "doc_9_Экспертиза_PM_Процессы_KM_99_10002_П1001.md"
    path.write_text(HEADING_TEMPLATE, encoding="utf-8")
    doc = parse_document(path)

    assert doc.km_codes == ["КМ-99-10002"]
    assert len(doc.blocks) == 1
    block = doc.blocks[0]
    assert block.process_code == "П1001"
    assert block.tools == ["Платформа Process Mining от Сбер"]
    assert block.systems and block.replicas
    assert block.is_usable

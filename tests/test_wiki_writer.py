"""Тесты записи разобранных отчётов в страницы вики и связи графа."""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
sys.path.insert(0, str(Path(__file__).parent.parent / "src" / "gowiki" / "tools"))

import wiki_writer  # noqa: E402
from wiki_writer import (  # noqa: E402
    WikiBuilder,
    build,
    canonical_tool,
    tools_of_block,
)
from report_parser import parse_document  # noqa: E402


REPORT = """# Отчёт о результатах применения методологии

## Блок по процессу П1001

### 1. Процесс/КП:

- **Код процесса/клиентского пути (КП)**: П1001
- **Описание процесса/КП**: Условное описание.

### 2. Источники данных:

| № | Источник данных | Значение                    |
|---|-----------------|-----------------------------|
| 1 | АС              | АС Альфа         |
| 2 | Реплика         | Витрина V_TABLE_A             |

### 3. Данные:

- **Описание данных**: Экземпляр — номер заявки.
- **Оценка качества данных лога**: Замечаний нет.

### 4. Исследование:

- **Инструменты**: Платформа Process Mining от Сбер, MS EXCEL
- **Дашборд**: https://example.test/dash
- **Типы отклонений**: Выявлена зацикленность на этапе принятия решения.
"""


def _docs(tmp_path: Path, *files: tuple[str, str]):
    for name, text in files:
        (tmp_path / name).write_text(text, encoding="utf-8")
    return [parse_document(tmp_path / name) for name, _ in files]


# ---------------------------------------------------------------------------
# Приведение названий инструментов
# ---------------------------------------------------------------------------

def test_tool_variants_collapse_to_one_name():
    """Иначе один инструмент даёт десяток несвязанных узлов графа."""
    variants = [
        "Платформа Process Mining от Сбер",
        "Платформа Process Mining от Сбербанка",
        "платформа Process Mining",
        "Sber Process Mining",
    ]
    names = {canonical_tool(v)[0] for v in variants}
    assert names == {"Платформа Process Mining от Сбер"}


def test_known_tool_is_found_inside_prose():
    """Часть отчётов пишет в поле фразу, а не список."""
    tools = tools_of_block(
        ["Исследование проводилось с помощью платформы Process Mining от Сбер"])
    assert ("Платформа Process Mining от Сбер", "platform") in tools


def test_platform_features_are_not_tools():
    """«Граф», «Фильтры» — функции платформы, а не инструменты."""
    for value in ("Граф", "Фильтры", "Количество операций и переходов"):
        assert canonical_tool(value) is None


def test_unknown_latin_tool_is_kept():
    """Неизвестный инструмент лучше сохранить, чем потерять связь."""
    assert canonical_tool("DataLab AI")[0] == "DataLab AI"


# ---------------------------------------------------------------------------
# Источники данных
# ---------------------------------------------------------------------------

def test_system_list_is_split_into_separate_sources():
    """«АС ЕФС, АС ВиС, СБОЛ» — три системы, а не один узел графа."""
    sources = wiki_writer.data_sources_of_block(["АС ЕФС, АС ВиС, СБОЛ"], [], [])
    assert [name for name, _ in sources] == ["АС ЕФС", "АС ВиС", "СБОЛ"]
    assert all(kind == "system" for _, kind in sources)


def test_latin_and_cyrillic_lookalikes_are_one_source():
    """«АРМ» и «APM» выглядят одинаково — в графе это должен быть один узел."""
    assert (wiki_writer._normalize_key("АС @900/АРМ SberTone")
            == wiki_writer._normalize_key("АС @900/APM SberTone"))


def test_punctuation_variants_are_one_source():
    assert (wiki_writer._normalize_key("АС ЕФС.ФЛ.Платформа")
            == wiki_writer._normalize_key("АС ЕФС ФЛ Платформа"))


def test_replica_is_reduced_to_its_identifier():
    """Пояснение у каждого исследования своё и мешает узлам склеиться."""
    assert wiki_writer.normalize_replica(
        "custom_rozn_sbolpro.sbol_events по подписке в АС Супермаркет данных"
    ) == "custom_rozn_sbolpro.sbol_events"


def test_replica_without_identifier_is_kept_whole():
    value = "Аналитические витрины канала Гамма"
    assert wiki_writer.normalize_replica(value) == value


def test_absence_of_source_is_not_a_source():
    """Регресс: «Нет дополнительных источников» превращалось в узел с 14 связями.

    Слагификатор выбрасывает «нет» как стоп-слово, и от фразы оставалось
    «дополнительных источников» — неотличимо от названия системы.
    """
    for value in ("Нет дополнительных источников", "нет дополнительного источника",
                  "Реплики отсутствуют", "Не использовались"):
        assert wiki_writer.data_sources_of_block([], [], [value]) == []


def test_prose_in_other_field_is_dropped():
    sources = wiki_writer.data_sources_of_block(
        [], [], ["Выгрузка получена по ЗНО в формате xlsx от владельцев процесса"])
    assert sources == []


def test_real_source_in_other_field_is_kept():
    sources = wiki_writer.data_sources_of_block([], [], ["СПС Консультант Плюс"])
    assert sources == [("СПС Консультант Плюс", "other")]


def test_same_source_across_studies_is_one_page(tmp_path: Path):
    """Ради этого всё и делалось: система, использованная в двух проверках,
    должна быть одним узлом с двумя связями."""
    report_two = REPORT.replace("АС Альфа", "АС Альфа, АС Бета")
    docs = _docs(
        tmp_path,
        ("doc_1_Экспертиза_PM_Процессы_KM_99_10002_П1001.md", REPORT),
        ("doc_2_Экспертиза_PM_Процессы_KM_99_10003_П1002.md", report_two),
    )
    builder = build(docs)
    titles = [p.frontmatter["title"] for p in builder.pages.values()
              if p.kind == "data_sources"]
    assert titles.count("АС Альфа") == 1
    assert "АС Бета" in titles


# ---------------------------------------------------------------------------
# Страницы и дедупликация
# ---------------------------------------------------------------------------

def test_same_process_in_two_documents_is_one_page(tmp_path: Path):
    """Повторные проверки одного процесса — один узел с несколькими связями."""
    docs = _docs(
        tmp_path,
        ("doc_1_Экспертиза_PM_Процессы_KM_99_10002_П1001.md", REPORT),
        ("doc_2_Экспертиза_PM_Процессы_KM_99_10003_П1001.md", REPORT),
    )
    builder = build(docs)
    processes = [p for p in builder.pages.values() if p.kind == "processes"]
    assert [p.slug for p in processes] == ["p1001"]

    investigates = [e for e in builder.edges if e["type"] == "investigates"]
    assert len(investigates) == 2


def test_pages_of_every_expected_kind_are_created(tmp_path: Path):
    docs = _docs(tmp_path,
                 ("doc_1_Экспертиза_PM_Процессы_KM_99_10002_П1001.md", REPORT))
    kinds = {p.kind for p in build(docs).pages.values()}
    assert kinds >= {"documents", "studies", "processes",
                     "data_sources", "tools", "findings", "topics"}


# ---------------------------------------------------------------------------
# Связи
# ---------------------------------------------------------------------------

def test_edges_follow_the_schema(tmp_path: Path):
    docs = _docs(tmp_path,
                 ("doc_1_Экспертиза_PM_Процессы_KM_99_10002_П1001.md", REPORT))
    builder = build(docs)
    types = {e["type"] for e in builder.edges}
    assert {"contains", "investigates", "uses_data_source",
            "uses_tool", "reveals", "affects", "belongs_to"} <= types
    assert builder.rejected_edges == []


def test_edge_with_wrong_endpoints_is_rejected():
    """Схема не должна пускать связь между неподходящими сущностями."""
    builder = WikiBuilder()
    builder.add_page("tools", "pm4py", {"title": "PM4Py"})
    builder.add_page("processes", "p1", {"title": "П1"})
    builder.add_edge("tools/pm4py", "processes/p1", "investigates")
    assert builder.edges == []
    assert builder.rejected_edges


def test_duplicate_edges_are_collapsed():
    builder = WikiBuilder()
    builder.add_page("studies", "s1", {"title": "S"})
    builder.add_page("processes", "p1", {"title": "П1"})
    for _ in range(3):
        builder.add_edge("studies/s1", "processes/p1", "investigates")
    assert len(builder.edges) == 1


# ---------------------------------------------------------------------------
# Обратные ссылки
# ---------------------------------------------------------------------------

def test_process_page_lists_its_studies_and_findings(tmp_path: Path):
    """Ради этого списка обратные ссылки и нужны: открыв процесс, видно все
    его проверки без обхода графа."""
    docs = _docs(
        tmp_path,
        ("doc_1_Экспертиза_PM_Процессы_KM_99_10002_П1001.md", REPORT),
        ("doc_2_Экспертиза_PM_Процессы_KM_99_10003_П1001.md", REPORT),
    )
    body = build(docs).pages["processes/p1001"].body
    assert "## Исследования" in body
    assert "## Находки" in body
    assert body.count("[[km-99-10002-p1001]]") == 1
    assert "[[km-99-10003-p1001]]" in body


def test_study_page_lists_findings_not_the_other_way(tmp_path: Path):
    """Связь reveals идёт от исследования — секция должна быть на нём."""
    docs = _docs(tmp_path,
                 ("doc_1_Экспертиза_PM_Процессы_KM_99_10002_П1001.md", REPORT))
    builder = build(docs)
    assert "## Находки" in builder.pages["studies/km-99-10002-p1001"].body


def test_section_heading_is_not_duplicated(tmp_path: Path):
    docs = _docs(tmp_path,
                 ("doc_1_Экспертиза_PM_Процессы_KM_99_10002_П1001.md", REPORT))
    body = build(docs).pages["topics/protsessy"].body
    assert body.count("## Документы") == 1


# ---------------------------------------------------------------------------
# Запись на диск
# ---------------------------------------------------------------------------

def test_write_produces_valid_pages_and_edges(tmp_path: Path):
    src = tmp_path / "src"
    src.mkdir()
    docs = _docs(src, ("doc_1_Экспертиза_PM_Процессы_KM_99_10002_П1001.md", REPORT))
    wiki = tmp_path / "wiki"
    counts = build(docs).write(wiki)

    page = (wiki / "processes" / "p1001.md").read_text(encoding="utf-8")
    assert page.startswith("---\n")
    assert "code: П1001" in page

    edges = (wiki / "graph" / "edges.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(edges) == counts["edges"] > 0


def test_dry_run_writes_nothing(tmp_path: Path):
    src = tmp_path / "src"
    src.mkdir()
    docs = _docs(src, ("doc_1_Экспертиза_PM_Процессы_KM_99_10002_П1001.md", REPORT))
    wiki = tmp_path / "wiki"
    build(docs).write(wiki, dry_run=True)
    assert not wiki.exists()


def test_reference_documents_produce_no_studies(tmp_path: Path):
    """Справочный документ даёт страницу и узел онтологии, но не исследование."""
    docs = _docs(tmp_path, (
        "doc_4_Методологии_и_инструкции_Определение_PM__.md",
        "# Что такое Process Mining\n\nДисциплина на стыке data science.\n",
    ))
    builder = build(docs)
    assert not [p for p in builder.pages.values() if p.kind == "studies"]
    assert [p for p in builder.pages.values() if p.kind == "documents"]


# ---------------------------------------------------------------------------
# Очистка устаревших страниц
# ---------------------------------------------------------------------------

def _built_wiki(tmp_path: Path) -> tuple[Path, list]:
    src = tmp_path / "src"
    src.mkdir()
    docs = _docs(src, ("doc_1_Экспертиза_PM_Процессы_KM_99_10002_П1001.md", REPORT))
    wiki = tmp_path / "wiki"
    build(docs).write(wiki)
    return wiki, docs


def test_manifest_records_generated_pages(tmp_path: Path):
    wiki, _ = _built_wiki(tmp_path)
    manifest = json.loads(
        (wiki / wiki_writer.MANIFEST_NAME).read_text(encoding="utf-8"))
    assert "processes/p1001.md" in manifest["pages"]


def test_clean_removes_page_that_is_no_longer_generated(tmp_path: Path):
    """Сущность исчезла из базы — её страница не должна остаться узлом-призраком."""
    wiki, docs = _built_wiki(tmp_path)
    stale = wiki / "processes" / "p9999.md"
    stale.write_text("---\ntitle: Устаревший\n---\n", encoding="utf-8")

    manifest_path = wiki / wiki_writer.MANIFEST_NAME
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["pages"].append("processes/p9999.md")
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    build(docs).write(wiki, clean=True)
    assert not stale.exists()


def test_clean_keeps_pages_it_did_not_create(tmp_path: Path):
    """Правку человека сборка уносить не должна — иначе очистка опаснее мусора."""
    wiki, docs = _built_wiki(tmp_path)
    handmade = wiki / "processes" / "zametka.md"
    handmade.write_text("---\ntitle: Заметка\n---\n", encoding="utf-8")

    build(docs).write(wiki, clean=True)
    assert handmade.exists()


def test_without_clean_nothing_is_removed(tmp_path: Path):
    wiki, docs = _built_wiki(tmp_path)
    stale = wiki / "processes" / "p9999.md"
    stale.write_text("---\ntitle: Устаревший\n---\n", encoding="utf-8")

    manifest_path = wiki / wiki_writer.MANIFEST_NAME
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["pages"].append("processes/p9999.md")
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    counts = build(docs).write(wiki)
    assert stale.exists()
    assert counts["removed"] == 0


def test_dry_run_with_clean_deletes_nothing(tmp_path: Path):
    wiki, docs = _built_wiki(tmp_path)
    page = wiki / "processes" / "p1001.md"
    build(docs).write(wiki, dry_run=True, clean=True)
    assert page.exists()


def test_dropped_tool_values_are_reported(tmp_path: Path):
    """Отброшенное не должно исчезать молча — иначе не заметить пропажу."""
    wiki_writer.DROPPED_TOOL_VALUES.clear()
    tools_of_block(["Фильтры"])
    assert "Фильтры" in wiki_writer.DROPPED_TOOL_VALUES

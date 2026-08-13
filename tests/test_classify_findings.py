"""Тесты классификации находок по типам неэффективностей.

Обращение к модели здесь не проверяется — вместо неё подставляется заглушка.
Проверяется всё остальное: сборка запроса, разбор ответа, отсев выдуманных
типов, запись результата и повторный запуск.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "src" / "gowiki" / "tools"))

import classify_findings as cf  # noqa: E402


class FakeProvider:
    """Заглушка модели: отдаёт заранее заданный ответ."""

    def __init__(self, response: str) -> None:
        self.response = response
        self.calls: list[list[dict]] = []

    def chat(self, messages: list[dict]) -> str:
        self.calls.append(messages)
        return self.response


@pytest.fixture
def wiki(tmp_path: Path) -> Path:
    def page(kind: str, slug: str, frontmatter: str, body: str = "") -> None:
        directory = tmp_path / kind
        directory.mkdir(parents=True, exist_ok=True)
        (directory / f"{slug}.md").write_text(
            f"---\n{frontmatter}\n---\n\n{body}\n", encoding="utf-8")

    page("inefficiency_types", "zatsiklennost",
         "title: Зацикленность\nslug: zatsiklennost\n"
         "definition: Повторное возникновение операции\ncategory: loop")
    page("inefficiency_types", "uzkoe-mesto",
         "title: Узкое место\nslug: uzkoe-mesto\n"
         "definition: Систематические задержки\ncategory: bottleneck")

    page("findings", "nahodka-1",
         "title: Зацикленность при выборе классификатора\nslug: nahodka-1\n"
         "study: proverka-1\nprocess: p1001\ninefficiency_types: []",
         "## Описание\n\nВыявлена зацикленность — 59704 случая.")
    page("findings", "nahodka-2",
         "title: Уже классифицированная\nslug: nahodka-2\n"
         "study: proverka-1\ninefficiency_types:\n- uzkoe-mesto",
         "## Описание\n\nТекст.")

    (tmp_path / "graph").mkdir(parents=True, exist_ok=True)
    (tmp_path / "graph" / "edges.jsonl").write_text("", encoding="utf-8")
    return tmp_path


# ---------------------------------------------------------------------------
# Чтение
# ---------------------------------------------------------------------------

def test_catalogue_is_loaded(wiki: Path):
    slugs = {item["slug"] for item in cf.load_catalogue(wiki)}
    assert slugs == {"zatsiklennost", "uzkoe-mesto"}


def test_already_classified_findings_are_skipped(wiki: Path):
    """Повторный прогон не должен тратить запросы на уже разобранное."""
    assert [f["slug"] for f in cf.load_findings(wiki)] == ["nahodka-1"]
    assert len(cf.load_findings(wiki, only_unclassified=False)) == 2


def test_prompt_carries_the_catalogue_and_the_finding(wiki: Path):
    catalogue = cf.load_catalogue(wiki)
    messages = cf.build_messages(cf.load_findings(wiki)[0], catalogue)
    assert "zatsiklennost" in messages[0]["content"]
    assert "59704" in messages[1]["content"]


# ---------------------------------------------------------------------------
# Разбор ответа
# ---------------------------------------------------------------------------

def test_types_are_parsed_from_a_fenced_answer(wiki: Path):
    provider = FakeProvider(
        '```json\n{"types": [{"slug": "zatsiklennost", '
        '"confidence": "high", "evidence": "выявлена зацикленность"}]}\n```')
    result = cf.classify(cf.load_findings(wiki)[0], cf.load_catalogue(wiki), provider)
    assert result == [{"slug": "zatsiklennost", "confidence": "high",
                       "evidence": "выявлена зацикленность"}]


def test_invented_types_are_dropped(wiki: Path):
    """Модель не должна заводить сущности, которых нет в справочнике."""
    provider = FakeProvider('{"types": [{"slug": "выдуманный", "confidence": "high"}]}')
    assert cf.classify(cf.load_findings(wiki)[0], cf.load_catalogue(wiki), provider) == []


def test_bad_confidence_falls_back_to_medium(wiki: Path):
    provider = FakeProvider('{"types": [{"slug": "uzkoe-mesto", "confidence": "ОЧЕНЬ"}]}')
    result = cf.classify(cf.load_findings(wiki)[0], cf.load_catalogue(wiki), provider)
    assert result[0]["confidence"] == "medium"
    assert result[0]["evidence"]  # обоснование обязательно по схеме связи


def test_empty_answer_means_no_type(wiki: Path):
    provider = FakeProvider('{"types": []}')
    assert cf.classify(cf.load_findings(wiki)[0], cf.load_catalogue(wiki), provider) == []


def test_unparseable_answer_raises(wiki: Path):
    provider = FakeProvider("Извините, не могу ответить.")
    with pytest.raises(ValueError):
        cf.classify(cf.load_findings(wiki)[0], cf.load_catalogue(wiki), provider)


# ---------------------------------------------------------------------------
# Запись
# ---------------------------------------------------------------------------

def test_results_are_written_to_page_and_graph(wiki: Path):
    types = [{"slug": "zatsiklennost", "confidence": "high", "evidence": "цитата"}]
    outcome = cf.apply_results(wiki, {"nahodka-1": types})

    assert outcome.classified == 1 and outcome.edges == 1
    page = (wiki / "findings" / "nahodka-1.md").read_text(encoding="utf-8")
    assert "zatsiklennost" in page

    edge = json.loads((wiki / "graph" / "edges.jsonl").read_text(encoding="utf-8").strip())
    assert edge["from"] == "findings/nahodka-1"
    assert edge["to"] == "inefficiency_types/zatsiklennost"
    assert edge["type"] == "classified_as"
    assert edge["confidence"] == "high"


def test_second_run_adds_no_duplicate_edges(wiki: Path):
    types = [{"slug": "zatsiklennost", "confidence": "high", "evidence": "цитата"}]
    cf.apply_results(wiki, {"nahodka-1": types})
    outcome = cf.apply_results(wiki, {"nahodka-1": types})
    assert outcome.edges == 0


def test_finding_without_a_type_is_counted_separately(wiki: Path):
    outcome = cf.apply_results(wiki, {"nahodka-1": []})
    assert outcome.unmatched == 1 and outcome.edges == 0


def test_dry_run_changes_nothing(wiki: Path):
    before = (wiki / "findings" / "nahodka-1.md").read_text(encoding="utf-8")
    types = [{"slug": "zatsiklennost", "confidence": "high", "evidence": "цитата"}]
    cf.apply_results(wiki, {"nahodka-1": types}, dry_run=True)
    assert (wiki / "findings" / "nahodka-1.md").read_text(encoding="utf-8") == before
    assert (wiki / "graph" / "edges.jsonl").read_text(encoding="utf-8") == ""

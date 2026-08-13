"""Тесты экспорта графа в самодостаточный HTML."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))
sys.path.insert(0, str(Path(__file__).parent.parent / "src" / "gowiki" / "tools"))

from graph_export import export, load_links, load_nodes, subgraph  # noqa: E402


@pytest.fixture
def wiki(tmp_path: Path) -> Path:
    """Маленькая вики: процесс, две проверки, находка, инструмент."""
    def page(kind: str, slug: str, title: str) -> None:
        directory = tmp_path / kind
        directory.mkdir(parents=True, exist_ok=True)
        (directory / f"{slug}.md").write_text(
            f"---\ntitle: {title}\nslug: {slug}\n---\n\n## Описание\n",
            encoding="utf-8")

    page("processes", "p1001", "П1001")
    page("studies", "proverka-1", "Проверка 1")
    page("studies", "proverka-2", "Проверка 2")
    page("findings", "nahodka-1", "Зацикленность при выборе классификатора")
    page("tools", "pm-sber", "Платформа Process Mining от Сбер")
    page("terms", "odinokiy", "Термин без связей")

    edges = [
        {"from": "studies/proverka-1", "to": "processes/p1001", "type": "investigates"},
        {"from": "studies/proverka-2", "to": "processes/p1001", "type": "investigates"},
        {"from": "studies/proverka-1", "to": "findings/nahodka-1", "type": "reveals"},
        {"from": "studies/proverka-1", "to": "tools/pm-sber", "type": "uses_tool"},
    ]
    graph = tmp_path / "graph"
    graph.mkdir(parents=True, exist_ok=True)
    (graph / "edges.jsonl").write_text(
        "\n".join(json.dumps(edge, ensure_ascii=False) for edge in edges) + "\n",
        encoding="utf-8")
    return tmp_path


def test_nodes_take_title_from_frontmatter(wiki: Path):
    nodes = load_nodes(wiki)
    assert nodes["processes/p1001"]["label"] == "П1001"
    assert nodes["processes/p1001"]["type"] == "processes"


def test_links_are_read_from_edges(wiki: Path):
    assert len(load_links(wiki)) == 4


def test_subgraph_keeps_only_the_neighbourhood(wiki: Path):
    """Полный граф на полторы тысячи связей нечитаем — Мария просила срез."""
    nodes, links = subgraph(load_nodes(wiki), load_links(wiki),
                            "processes/p1001", depth=1)
    assert set(nodes) == {"processes/p1001", "studies/proverka-1", "studies/proverka-2"}
    assert all(link["type"] == "investigates" for link in links)


def test_subgraph_depth_two_reaches_findings(wiki: Path):
    nodes, _ = subgraph(load_nodes(wiki), load_links(wiki),
                        "processes/p1001", depth=2)
    assert "findings/nahodka-1" in nodes
    assert "tools/pm-sber" in nodes
    assert "terms/odinokiy" not in nodes


def test_unknown_center_is_reported(wiki: Path):
    with pytest.raises(KeyError):
        subgraph(load_nodes(wiki), load_links(wiki), "processes/net-takogo", depth=1)


def test_export_produces_self_contained_html(wiki: Path, tmp_path: Path):
    """В контуре нет ни сети, ни Obsidian — файл должен работать сам по себе."""
    output = tmp_path / "graph.html"
    result = export(wiki, output)
    html = output.read_text(encoding="utf-8")

    assert result["nodes"] == 6
    assert "__GRAPH_DATA__" not in html
    assert "П1001" in html
    assert "<script" in html and "src=" not in html.split("<script")[1][:200]


def test_export_of_subgraph_is_smaller(wiki: Path, tmp_path: Path):
    full = export(wiki, tmp_path / "full.html")
    part = export(wiki, tmp_path / "part.html", center="processes/p1001", depth=1)
    assert part["nodes"] < full["nodes"]

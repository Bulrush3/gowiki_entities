#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Экспорт графа вики в самодостаточный HTML.

Зачем
-----
В закрытом контуре Obsidian недоступен, а поднимать веб-сервер ради показа
графа — лишнее звено. Здесь граф укладывается прямо в один HTML-файл: его
достаточно открыть в браузере, и он работает без сети, без установки
и без запущенных процессов.

Шаблон визуализации взят из ветки Ивана (`runtime/templates/
interactive_graph.html.tmpl`) — там уже сделаны раскладка, зум, фильтры по
типам сущностей, фильтр по типу связи, поиск и панель выбранного узла.
Переписан только список цветов и подписей под нашу сущностную модель.

Использование
-------------
    python graph_export.py wiki/ --output wiki/graph.html
    python graph_export.py wiki/ --center processes/p2877 --depth 2
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import deque
from datetime import datetime, timezone
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

try:
    from runtime.loader import ENTITY_DIRS
except Exception:  # pragma: no cover — экспорт не должен зависеть от схемы
    ENTITY_DIRS = []

_FRONTMATTER_RE = re.compile(r"^---\s*\n(.*?)\n---\s*\n?", re.DOTALL)
_PLACEHOLDER = "__GRAPH_DATA__"
_TEMPLATE = "interactive_graph.html.tmpl"


def _read_frontmatter(path: Path) -> dict:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return {}
    match = _FRONTMATTER_RE.match(text)
    if not match:
        return {}
    try:
        data = yaml.safe_load(match.group(1)) or {}
    except yaml.YAMLError:
        return {}
    return data if isinstance(data, dict) else {}


def _entity_dirs(wiki_root: Path) -> list[str]:
    """Виды сущностей: из схемы, а если она недоступна — по папкам вики."""
    if ENTITY_DIRS:
        return list(ENTITY_DIRS)
    return sorted(
        item.name for item in wiki_root.iterdir()
        if item.is_dir() and item.name not in {"graph", "metadata", "visualizations"}
    )


def load_nodes(wiki_root: Path) -> dict[str, dict]:
    nodes: dict[str, dict] = {}
    for kind in _entity_dirs(wiki_root):
        directory = wiki_root / kind
        if not directory.is_dir():
            continue
        for path in sorted(directory.glob("*.md")):
            frontmatter = _read_frontmatter(path)
            node_id = f"{kind}/{path.stem}"
            description = str(
                frontmatter.get("definition")
                or frontmatter.get("description")
                or frontmatter.get("data_description")
                or ""
            )
            tags = frontmatter.get("tags") or []
            if not isinstance(tags, list):
                tags = [str(tags)]
            label = str(frontmatter.get("title") or path.stem)
            nodes[node_id] = {
                "id": node_id,
                "type": kind,
                "label": label,
                "description": description[:600],
                "tags": [str(tag) for tag in tags],
                # Поле для поиска в интерфейсе: искать только по названию мало.
                # Запрос «редизайн» должен находить признаки редизайна, у
                # которых это слово стоит в теге и в определении, а не в имени.
                "search": " ".join([label, node_id, *map(str, tags),
                                    description[:400]]).lower(),
                "path": str(path.relative_to(wiki_root)),
            }
    return nodes


def load_links(wiki_root: Path) -> list[dict]:
    edges_path = wiki_root / "graph" / "edges.jsonl"
    if not edges_path.is_file():
        return []
    links: list[dict] = []
    for line in edges_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            edge = json.loads(line)
        except json.JSONDecodeError:
            continue
        source, target = str(edge.get("from", "")), str(edge.get("to", ""))
        if not source or not target:
            continue
        links.append({
            "id": f"{source}|{edge.get('type')}|{target}",
            "from": source,
            "to": target,
            "type": str(edge.get("type", "related_to")),
            "confidence": edge.get("confidence"),
            "evidence": str(edge.get("evidence", ""))[:300],
            "derived": False,
        })
    return links


def subgraph(nodes: dict[str, dict], links: list[dict],
             center: str, depth: int) -> tuple[dict[str, dict], list[dict]]:
    """Оставить только окрестность узла.

    Полный граф на полторы тысячи связей рассматривать тяжело — Мария об этом
    и говорила. Срез под конкретный вопрос читается.
    """
    if center not in nodes:
        raise KeyError(center)

    adjacency: dict[str, set[str]] = {}
    for link in links:
        adjacency.setdefault(link["from"], set()).add(link["to"])
        adjacency.setdefault(link["to"], set()).add(link["from"])

    reachable = {center}
    frontier = deque([(center, 0)])
    while frontier:
        node_id, distance = frontier.popleft()
        if distance >= depth:
            continue
        for neighbour in adjacency.get(node_id, ()):
            if neighbour not in reachable:
                reachable.add(neighbour)
                frontier.append((neighbour, distance + 1))

    kept_nodes = {node_id: node for node_id, node in nodes.items() if node_id in reachable}
    kept_links = [link for link in links
                  if link["from"] in reachable and link["to"] in reachable]
    return kept_nodes, kept_links


def _template_path() -> Path:
    return Path(__file__).resolve().parents[3] / "runtime" / "templates" / _TEMPLATE


def render(nodes: dict[str, dict], links: list[dict]) -> str:
    graph = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "nodes": sorted(nodes.values(), key=lambda item: (item["type"], item["label"])),
        "links": links,
    }
    # Экранирование, чтобы данные не разорвали <script> и не сломали парсер.
    serialized = (
        json.dumps(graph, ensure_ascii=False)
        .replace("</", "<\\/")
        .replace(" ", "\\u2028")
        .replace(" ", "\\u2029")
    )
    template = _template_path().read_text(encoding="utf-8")
    if _PLACEHOLDER not in template:
        raise ValueError(f"В шаблоне {_template_path()} нет метки {_PLACEHOLDER}")
    return template.replace(_PLACEHOLDER, serialized)


def export(wiki_root: Path, output: Path,
           center: str | None = None, depth: int = 2) -> dict:
    nodes = load_nodes(wiki_root)
    links = load_links(wiki_root)
    if center:
        nodes, links = subgraph(nodes, links, center, depth)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(render(nodes, links), encoding="utf-8")
    return {"nodes": len(nodes), "links": len(links), "path": str(output)}


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Экспорт графа вики в самодостаточный HTML.")
    parser.add_argument("wiki", help="папка вики")
    parser.add_argument("--output", help="куда записать (по умолчанию <wiki>/graph.html)")
    parser.add_argument("--center", help="узел, вокруг которого строить срез, "
                                         "например processes/p2877")
    parser.add_argument("--depth", type=int, default=2,
                        help="глубина среза в переходах (по умолчанию 2)")
    args = parser.parse_args()

    wiki_root = Path(args.wiki)
    if not wiki_root.is_dir():
        print(f"ОШИБКА: папка вики не найдена: {wiki_root}", file=sys.stderr)
        return 1

    output = Path(args.output) if args.output else wiki_root / "graph.html"
    try:
        result = export(wiki_root, output, args.center, args.depth)
    except KeyError as exc:
        print(f"ОШИБКА: узел не найден: {exc}", file=sys.stderr)
        return 1

    print(f"Узлов: {result['nodes']}")
    print(f"Связей: {result['links']}")
    print(f"Файл: {Path(result['path']).resolve()}")
    print("Открывается в браузере как есть — сервер и интернет не нужны.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

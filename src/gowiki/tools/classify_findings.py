#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Классификация находок по типам неэффективностей.

Что делает
----------
Каждая находка из отчёта — уникальный текст («Выявлена зацикленность в части
неоднократного выбора полей классификатора — 59704 случая»). Справочник типов
собран отдельно, из глоссария и методологии. Здесь одно связывается с другим:
находке проставляются типы, и в граф пишутся рёбра `classified_as`.

Без этого шага вопрос «в каких процессах встречалась зацикленность» не
работает: совпадение слова в тексте — случайность, а не связь.

Это единственное место пайплайна, где нужна модель. Всё остальное —
детерминированный разбор.

Подключение
-----------
Обращение идёт по OpenAI-совместимому пути (`POST {base}/chat/completions`,
`Authorization: Bearer <token>`) — ровно так, как это работает в DataLab.
Ничего, кроме стандартной библиотеки, не требуется.

    export GIGACHAT_API_URL=...      # или --base-url
    export JPY_API_TOKEN=...         # или --token

Использование
-------------
    python classify_findings.py wiki_pm/ --limit 5 --dry-run   # проба
    python classify_findings.py wiki_pm/                       # весь прогон
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

import yaml

_FRONTMATTER_RE = re.compile(r"^---\s*\n(.*?)\n---\s*\n?", re.DOTALL)
_DEFAULT_MODEL = "GigaChat-2"
_CONFIDENCE = {"high", "medium", "low"}


# ---------------------------------------------------------------------------
# Обращение к модели
# ---------------------------------------------------------------------------

@dataclass
class Provider:
    base_url: str
    token: str
    model: str = _DEFAULT_MODEL
    timeout: float = 60.0
    retries: int = 3

    def chat(self, messages: list[dict]) -> str:
        body = json.dumps({
            "model": self.model,
            "messages": messages,
            "temperature": 0.0,
            "n": 1,
        }, ensure_ascii=False).encode("utf-8")
        request = urllib.request.Request(
            self.base_url.rstrip("/") + "/chat/completions",
            data=body,
            headers={
                "Authorization": f"Bearer {self.token}",
                "Content-Type": "application/json",
            },
        )
        delay = 2.0
        for attempt in range(self.retries):
            try:
                with urllib.request.urlopen(request, timeout=self.timeout) as response:
                    payload = json.loads(response.read().decode("utf-8"))
                return payload["choices"][0]["message"]["content"]
            except urllib.error.HTTPError as exc:
                # Токен в тексте ошибки не печатаем — она уходит в лог.
                if exc.code in (429, 500, 502, 503, 504) and attempt < self.retries - 1:
                    time.sleep(delay * (2 ** attempt))
                    continue
                raise RuntimeError(f"HTTP {exc.code} от шлюза модели") from None
            except (urllib.error.URLError, TimeoutError) as exc:
                if attempt < self.retries - 1:
                    time.sleep(delay * (2 ** attempt))
                    continue
                raise RuntimeError(f"нет связи со шлюзом модели: {exc.reason}") from None
        raise RuntimeError("модель не ответила")


def extract_json(text: str) -> dict:
    """Достать JSON из ответа: как есть, из ```-блока или первый объект."""
    for candidate in (text, *_fenced(text), *_braced(text)):
        try:
            value = json.loads(candidate)
        except (json.JSONDecodeError, TypeError):
            continue
        if isinstance(value, dict):
            return value
    raise ValueError("в ответе модели нет валидного JSON")


def _fenced(text: str) -> list[str]:
    match = re.search(r"```(?:json)?\s*\n(.*?)```", text, re.DOTALL)
    return [match.group(1).strip()] if match else []


def _braced(text: str) -> list[str]:
    start = text.find("{")
    if start == -1:
        return []
    depth = 0
    for index, char in enumerate(text[start:], start):
        depth += (char == "{") - (char == "}")
        if depth == 0:
            return [text[start:index + 1]]
    return []


# ---------------------------------------------------------------------------
# Чтение вики
# ---------------------------------------------------------------------------

def _read_page(path: Path) -> tuple[dict, str]:
    text = path.read_text(encoding="utf-8")
    match = _FRONTMATTER_RE.match(text)
    if not match:
        return {}, text
    try:
        data = yaml.safe_load(match.group(1)) or {}
    except yaml.YAMLError:
        return {}, text
    return (data if isinstance(data, dict) else {}), text[match.end():]


# Записи раздела 7 глоссария, которые типами неэффективности не являются.
# Часть — определения самого понятия («Отклонение — несоответствие между
# фактическим выполнением процесса и его моделью»), часть — методы анализа.
# Классифицировать находку как «Отклонение» бессмысленно: это верно про все
# находки сразу, и в графе такой тип собирает всё подряд, ничего не различая.
GENERIC_TYPES = frozenset({
    # общие понятия
    "otklonenie", "neeffektivnost", "anomaliya", "variant-protsessa",
    # методы анализа, а не типы неэффективности
    "root-cause-analysis", "sravnitelnyy-analiz", "graf-sootvetstviy",
    "ispravlenie-protsessa", "proverka-sootvetstviya-normam",
})


def load_catalogue(wiki_root: Path, allow_generic: bool = False) -> list[dict]:
    """Справочник типов неэффективностей."""
    items: list[dict] = []
    for path in sorted((wiki_root / "inefficiency_types").glob("*.md")):
        if not allow_generic and path.stem in GENERIC_TYPES:
            continue
        frontmatter, _ = _read_page(path)
        items.append({
            "slug": path.stem,
            "title": str(frontmatter.get("title") or path.stem),
            "definition": str(frontmatter.get("definition") or "")[:220],
        })
    return items


def load_findings(wiki_root: Path, only_unclassified: bool = True) -> list[dict]:
    """Находки из отчётов."""
    items: list[dict] = []
    for path in sorted((wiki_root / "findings").glob("*.md")):
        frontmatter, body = _read_page(path)
        existing = frontmatter.get("inefficiency_types") or []
        if only_unclassified and existing:
            continue
        items.append({
            "slug": path.stem,
            "path": path,
            "title": str(frontmatter.get("title") or path.stem),
            "text": " ".join(body.split())[:1500],
            "process": frontmatter.get("process", ""),
        })
    return items


# ---------------------------------------------------------------------------
# Классификация
# ---------------------------------------------------------------------------

def build_messages(finding: dict, catalogue: list[dict]) -> list[dict]:
    listing = "\n".join(
        f"- {item['slug']}: {item['title']}"
        + (f" — {item['definition']}" if item["definition"] else "")
        for item in catalogue
    )
    return [
        {
            "role": "system",
            "content": (
                "Ты классифицируешь находки внутреннего аудита процессов по "
                "справочнику типов неэффективностей.\n\n"
                "Правила:\n"
                "1. Выбирай только slug из справочника. Ничего не придумывай.\n"
                "2. Если подходящего типа нет — верни пустой список.\n"
                "3. Обычно подходит один-два типа, редко больше трёх.\n"
                "4. evidence — короткая цитата из текста находки, обосновывающая выбор.\n\n"
                f"Справочник:\n{listing}\n\n"
                'Ответ строго JSON: {"types": [{"slug": "...", '
                '"confidence": "high|medium|low", "evidence": "..."}]}'
            ),
        },
        {
            "role": "user",
            "content": f"Находка: {finding['title']}\n\nТекст: {finding['text']}",
        },
    ]


def classify(finding: dict, catalogue: list[dict], provider: Provider) -> list[dict]:
    """Определить типы для одной находки. Возвращает проверенные записи."""
    raw = provider.chat(build_messages(finding, catalogue))
    payload = extract_json(raw)
    known = {item["slug"] for item in catalogue}

    result: list[dict] = []
    for entry in payload.get("types") or []:
        if not isinstance(entry, dict):
            continue
        slug = str(entry.get("slug", "")).strip()
        # Модель может назвать тип, которого нет в справочнике — такие
        # отбрасываем: иначе в графе появятся узлы, которых никто не заводил.
        if slug not in known:
            continue
        confidence = str(entry.get("confidence", "medium")).lower()
        result.append({
            "slug": slug,
            "confidence": confidence if confidence in _CONFIDENCE else "medium",
            "evidence": " ".join(str(entry.get("evidence", "")).split())[:300]
                        or f"классификация находки {finding['slug']}",
        })
    return result


# ---------------------------------------------------------------------------
# Запись результата
# ---------------------------------------------------------------------------

@dataclass
class Outcome:
    classified: int = 0
    unmatched: int = 0
    edges: int = 0
    failures: list[str] = field(default_factory=list)


def prune_generic(wiki_root: Path, dry_run: bool = False) -> dict[str, int]:
    """Снять уже проставленные зонтичные типы — без обращения к модели.

    Нужно, когда прогон уже сделан со старым справочником: переклассификация
    стоила бы ещё столько же времени, а метки вида «Отклонение» снимаются
    механически — список общих понятий известен заранее.
    """
    removed_edges = 0
    edges_path = wiki_root / "graph" / "edges.jsonl"
    if edges_path.is_file():
        kept: list[str] = []
        for line in edges_path.read_text(encoding="utf-8").splitlines():
            stripped = line.strip()
            if not stripped:
                continue
            try:
                edge = json.loads(stripped)
            except json.JSONDecodeError:
                kept.append(stripped)
                continue
            target = str(edge.get("to", "")).split("/")[-1]
            if edge.get("type") == "classified_as" and target in GENERIC_TYPES:
                removed_edges += 1
                continue
            kept.append(stripped)
        if not dry_run:
            edges_path.write_text("\n".join(kept) + ("\n" if kept else ""),
                                  encoding="utf-8")

    touched_pages = 0
    for path in sorted((wiki_root / "findings").glob("*.md")):
        frontmatter, body = _read_page(path)
        types = frontmatter.get("inefficiency_types") or []
        if not isinstance(types, list):
            continue
        cleaned = [str(item) for item in types if str(item) not in GENERIC_TYPES]
        if len(cleaned) == len(types):
            continue
        touched_pages += 1
        if dry_run:
            continue
        frontmatter["inefficiency_types"] = cleaned
        rendered = yaml.dump(frontmatter, allow_unicode=True,
                             default_flow_style=False, sort_keys=False).strip()
        path.write_text(f"---\n{rendered}\n---\n\n{body.strip()}\n", encoding="utf-8")

    return {"edges": removed_edges, "pages": touched_pages}


def apply_results(wiki_root: Path, results: dict[str, list[dict]],
                  dry_run: bool = False) -> Outcome:
    """Проставить типы в страницах находок и дописать рёбра графа."""
    outcome = Outcome()
    edges_path = wiki_root / "graph" / "edges.jsonl"
    existing_edges: set[tuple[str, str, str]] = set()
    if edges_path.is_file():
        for line in edges_path.read_text(encoding="utf-8").splitlines():
            try:
                edge = json.loads(line)
            except json.JSONDecodeError:
                continue
            existing_edges.add((edge.get("from", ""), edge.get("to", ""),
                                edge.get("type", "")))

    new_lines: list[str] = []
    for finding_slug, types in results.items():
        if not types:
            outcome.unmatched += 1
            continue
        outcome.classified += 1

        path = wiki_root / "findings" / f"{finding_slug}.md"
        if path.is_file() and not dry_run:
            frontmatter, body = _read_page(path)
            frontmatter["inefficiency_types"] = [item["slug"] for item in types]
            rendered = yaml.dump(frontmatter, allow_unicode=True,
                                 default_flow_style=False, sort_keys=False).strip()
            path.write_text(f"---\n{rendered}\n---\n\n{body.strip()}\n",
                            encoding="utf-8")

        for item in types:
            key = (f"findings/{finding_slug}",
                   f"inefficiency_types/{item['slug']}", "classified_as")
            if key in existing_edges:
                continue
            existing_edges.add(key)
            outcome.edges += 1
            new_lines.append(json.dumps({
                "from": key[0],
                "to": key[1],
                "type": "classified_as",
                "confidence": item["confidence"],
                "evidence": item["evidence"],
                "date": time.strftime("%Y-%m-%d"),
            }, ensure_ascii=False))

    if new_lines and not dry_run:
        edges_path.parent.mkdir(parents=True, exist_ok=True)
        with edges_path.open("a", encoding="utf-8") as handle:
            handle.write("\n".join(new_lines) + "\n")

    return outcome


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main() -> int:
    parser = argparse.ArgumentParser(
        description="Классификация находок по типам неэффективностей.")
    parser.add_argument("wiki", help="папка вики")
    parser.add_argument("--base-url", default=os.getenv("GIGACHAT_API_URL", ""),
                        help="адрес шлюза (по умолчанию из GIGACHAT_API_URL)")
    parser.add_argument("--token", default=os.getenv("JPY_API_TOKEN", ""),
                        help="токен (по умолчанию из JPY_API_TOKEN)")
    parser.add_argument("--model", default=os.getenv("GOWIKI_MODEL", _DEFAULT_MODEL))
    parser.add_argument("--limit", type=int, default=0,
                        help="обработать только первые N находок (для пробы)")
    parser.add_argument("--prune-generic", action="store_true",
                        help="снять уже проставленные общие типы «Отклонение»/«Неэффективность» и выйти (модель не вызывается)")
    parser.add_argument("--allow-generic", action="store_true",
                        help="не исключать общие понятия («Отклонение», «Неэффективность») и методы анализа")
    parser.add_argument("--all", action="store_true",
                        help="переклассифицировать и те, у которых типы уже есть")
    parser.add_argument("--dry-run", action="store_true",
                        help="показать результат, ничего не записывая")
    args = parser.parse_args()

    wiki_root = Path(args.wiki)
    if not wiki_root.is_dir():
        print(f"ОШИБКА: папка вики не найдена: {wiki_root}", file=sys.stderr)
        return 1
    if args.prune_generic:
        stats = prune_generic(wiki_root, dry_run=args.dry_run)
        print(f"Снято связей на общие типы: {stats['edges']}")
        print(f"Затронуто страниц находок:  {stats['pages']}")
        if args.dry_run:
            print("\n--dry-run: ничего не записано.")
        return 0

    if not args.base_url or not args.token:
        print("ОШИБКА: не заданы адрес шлюза и токен "
              "(GIGACHAT_API_URL / JPY_API_TOKEN или --base-url/--token)",
              file=sys.stderr)
        return 1

    catalogue = load_catalogue(wiki_root, allow_generic=args.allow_generic)
    findings = load_findings(wiki_root, only_unclassified=not args.all)
    if args.limit:
        findings = findings[:args.limit]

    if not catalogue:
        print("ОШИБКА: справочник типов пуст — сначала соберите вики с глоссарием",
              file=sys.stderr)
        return 1
    if not findings:
        print("Все находки уже классифицированы. Для повтора — ключ --all.")
        return 0

    provider = Provider(args.base_url, args.token, args.model)
    hidden = 0 if args.allow_generic else len(GENERIC_TYPES)
    print(f"Типов в справочнике: {len(catalogue)}"
          + (f" (исключено общих понятий и методов: {hidden})" if hidden else ""))
    print(f"Находок к обработке: {len(findings)}")
    print(f"Модель: {args.model}\n")

    results: dict[str, list[dict]] = {}
    failures: list[str] = []
    for index, finding in enumerate(findings, start=1):
        try:
            types = classify(finding, catalogue, provider)
        except (RuntimeError, ValueError) as exc:
            failures.append(f"{finding['slug']}: {exc}")
            print(f"  [{index}/{len(findings)}] {finding['slug'][:44]} — ОШИБКА: {exc}")
            continue
        results[finding["slug"]] = types
        names = ", ".join(item["slug"] for item in types) or "— нет подходящего типа"
        print(f"  [{index}/{len(findings)}] {finding['slug'][:44]} -> {names}")

    outcome = apply_results(wiki_root, results, dry_run=args.dry_run)
    print()
    print(f"Классифицировано:  {outcome.classified}")
    print(f"Без типа:          {outcome.unmatched}")
    label = "Связей будет создано:" if args.dry_run else "Новых связей:     "
    print(f"{label} {outcome.edges}")
    if failures:
        print(f"Ошибок:            {len(failures)}")
        for line in failures[:5]:
            print(f"  {line}")
    if args.dry_run:
        print("\n--dry-run: ничего не записано.")
    else:
        print("\nВНИМАНИЕ: пересборка вики через wiki_writer перезапишет страницы "
              "находок — классификацию после неё нужно повторить.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

# gowiki

CLI-инструмент для построения персонального wiki-графа знаний из научных статей. Форк архитектуры AutoSci/OmegaWiki с заменой Claude Code на Gemini Flash через [Cloud.ru Foundation Models](https://cloud.ru).

> **Фаза 0 и 1 только** — CLI-агент без веб-интерфейса и базы данных. Все данные хранятся как Markdown-файлы в папке `wiki/`.

---

## Содержание

- [Как это работает](#как-это-работает)
- [Установка](#установка)
- [Настройка](#настройка)
- [Команды](#команды)
  - [gowiki prefill](#gowiki-prefill)
  - [gowiki discover](#gowiki-discover)
  - [gowiki ingest](#gowiki-ingest)
  - [gowiki ask](#gowiki-ask)
  - [gowiki check](#gowiki-check)
  - [gowiki fix-wiki](#gowiki-fix-wiki)
  - [gowiki init](#gowiki-init)
  - [gowiki ideate](#gowiki-ideate)
  - [gowiki edit](#gowiki-edit)
- [Структура wiki](#структура-wiki)
- [Граф знаний](#граф-знаний)
- [Obsidian](#obsidian)
- [Токеномика](#токеномика)
- [Архитектура](#архитектура)

---

## Как это работает

```
gowiki discover "process mining"
        ↓
  arXiv API → shortlist JSON + скачать PDF → raw/discovered/ + raw/papers/

gowiki ingest raw/discovered/arxiv-*.json
        ↓
  PDF текст + Semantic Scholar → Gemini Flash → wiki/papers/*.md
                                              → wiki/concepts/*.md
                                              → wiki/methods/*.md
                                              → wiki/graph/edges.jsonl

gowiki ask "What are the main conformance checking approaches?"
        ↓
  keyword search + граф → Gemini Flash → grounded ответ с источниками
```

Каждая команда детерминирована: LLM возвращает структурированный JSON, Python выполняет запись. Нет магии — каждый шаг можно проверить вручную.

---

## Установка

```bash
git clone https://gitverse.ru/paymerov1996/gowiki.git
cd gowiki

python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate

pip install -e ".[dev]"
```

Проверка:

```bash
gowiki --help
```

---

## Настройка

Создай `.env` в корне проекта:

```env
# Cloud.ru Foundation Models — обязательно
CLOUD_LLM_ACCESS_KEY=your_access_key_here

# Опционально
ARXIV_CATEGORIES=cs.LG,cs.CL,cs.AI,cs.CV,stat.ML
```

LLM-клиент использует `langchain_openai.ChatOpenAI` с Cloud.ru endpoint:

```python
ChatOpenAI(
    model="google/gemini-3-flash-preview",
    base_url="https://foundation-models.api.cloud.ru/v1",
    api_key=CLOUD_LLM_ACCESS_KEY,
    max_tokens=4000,
)
```

---

## Команды

### gowiki prefill

Заполняет `wiki/foundations/` базовыми концептами предметной области из каталога `skills/prefill/foundations-catalog.yaml`.

```bash
gowiki prefill NLP
gowiki prefill "process mining"
gowiki prefill --domain "machine learning"
```

**Запускать первым** — foundations нужны ingest для корректного построения рёбер. Если foundations пусты, ingest создаст дублирующие concepts вместо derived_from рёбер.

Создаёт: `wiki/foundations/*.md`

---

### gowiki discover

Ищет статьи на arXiv по запросу, ранжирует через LLM, сохраняет shortlist и скачивает PDF.

```bash
gowiki discover "process mining conformance checking"
gowiki discover "graph neural networks" --limit 15
gowiki discover "transformer attention" --output raw/discovered/my-list.json
```

Создаёт:
- `raw/discovered/arxiv-<timestamp>.json` — shortlist с relevance_score
- `raw/papers/<arxiv_id>.pdf` — скачанные PDF

**Workflow:**
1. arXiv API → raw results
2. Дедупликация против `wiki/papers/` (уже ingested — пропускаются)
3. LLM ранжирование по релевантности
4. Скачивание PDF для каждой статьи из shortlist

---

### gowiki ingest

Основная команда. Обрабатывает статьи и строит wiki + граф.

```bash
# из discover JSON (+ автоматически находит PDF в raw/papers/)
gowiki ingest raw/discovered/arxiv-20260616T091700Z.json

# glob по всем discover файлам
gowiki ingest raw/discovered/arxiv-*.json

# прямо PDF
gowiki ingest raw/papers/2401.12345.pdf

# arXiv ID напрямую
gowiki ingest 2301.07401

# несколько источников
gowiki ingest 2301.07401 raw/papers/my-paper.pdf raw/discovered/list.json

# dry-run — показать что будет создано без записи
gowiki ingest raw/discovered/arxiv-*.json --dry-run
```

**Что происходит для каждой статьи:**

1. **Загрузка** — metadata из JSON/arXiv + полный текст из PDF (если есть)
2. **Semantic Scholar** — citation_count, references, авторы (по arxiv_id)
3. **LLM анализ** — Gemini Flash генерирует:
   - `wiki/papers/<slug>.md` — Summary, Contributions, Limitations, Related
   - Список концептов (с определениями)
   - Список методов
   - Предлагаемые рёбра графа
4. **Concepts** — если концепт совпадает с foundation (порог 0.40 Jaccard) → `derived_from` ребро; иначе → `wiki/concepts/<slug>.md`
5. **Methods** → `wiki/methods/<slug>.md` + `uses_method` ребро
6. **People** — только для importance ≥ 4 → `wiki/people/<slug>.md` + `builds_on` ребро
7. **Citations** — stitching против уже ingested статей → `wiki/graph/citations.jsonl` + `builds_on` рёбра
8. **Topics** — обновление существующих topic-страниц, если теги совпадают
9. **Edges** → `wiki/graph/edges.jsonl`
10. **Obsidian wikilinks** — `## Relations` секция в `.md` файле

**Дедупликация:** статьи с уже существующим slug пропускаются.

---

### gowiki ask

Отвечает на вопрос, используя wiki как базу знаний.

```bash
gowiki ask "What are the main approaches to conformance checking?"
gowiki ask "Which papers use graph neural networks?" --verbose
```

**Что происходит:**
1. Токенизация запроса → keyword search по всем `wiki/` директориям
2. Expansion через граф (1 hop по `edges.jsonl`)
3. Контекст = релевантные страницы + рёбра графа
4. Gemini Flash → grounded ответ с источниками (slug-ссылки на страницы)

---

### gowiki check

Линтует wiki на соответствие схеме из `runtime/schema/`.

```bash
gowiki check
gowiki check --fix       # автоматически исправить fixable ошибки
```

Проверяет:
- Обязательные поля frontmatter (`title`, `slug`, `tags`, `importance`, ...)
- Допустимые значения enum (`status`, `maturity`, `type`, ...)
- Типы данных (`importance` должен быть int 1–5)
- Корректность рёбер (направление, типы endpoint'ов)
- Битые wikilinks

Вывод: 🔴 ошибки / 🟡 предупреждения / 🔵 инфо

---

### gowiki fix-wiki

Применяет автоматические исправления к wiki-файлам.

```bash
gowiki fix-wiki
gowiki fix-wiki --dry-run
```

Исправляет: отсутствующие поля с default-значениями, некорректные enum, нормализацию slug'ов.

---

### gowiki init

Создаёт topic-страницу и Summary для накопленного корпуса статей.

```bash
gowiki init "process mining"
gowiki init "conformance checking"
```

**Запускать после** нескольких `gowiki ingest` — LLM синтезирует обзор из накопленных данных.

Создаёт:
- `wiki/topics/<slug>.md` — навигационный хаб: связанные статьи, концепты, методы, открытые вопросы
- `wiki/Summary/<slug>-overview.md` — прозаический обзор исследовательской области
- Рёбра `topic → papers/concepts/methods` в `edges.jsonl`

---

### gowiki ideate

Генерирует исследовательские идеи на основе накопленного графа знаний.

```bash
gowiki ideate "process mining"
gowiki ideate "conformance checking" --limit 3
gowiki ideate "graph neural networks" --dry-run --verbose
```

**Что происходит:**
1. Keyword match → релевантные страницы (papers, concepts, topics, Summary)
2. Graph expansion (1 hop) → соседи
3. Релевантные рёбра → в контекст LLM
4. Gemini Flash → список идей (hypothesis, novelty, open_questions, origin_papers)
5. Запись в `wiki/ideas/<slug>.md` + рёбра `idea → papers` и `idea → concepts`

Каждая идея содержит: гипотезу, обоснование новизны, связанные статьи, открытые вопросы, priority (1–5), novelty_score (1–5), target_venue.

---

### gowiki edit

LLM-редактор wiki-страниц по текстовому запросу.

```bash
gowiki edit "expand methods section in topics/process-mining"
gowiki edit "add limitations to papers/soup-simplifying-event-knowledge"
gowiki edit "rewrite summary of concepts/conformance-checking to be more concise"
```

Работает через plan/apply: LLM предлагает план изменений → `safe_write` применяет с аудит-трейлом.

---

## Структура wiki

```
wiki/
├── papers/          # Основной корпус статей
│   └── <slug>.md    # frontmatter + Summary + Contributions + Limitations + Relations
│
├── concepts/        # Концепты, введённые или используемые статьями
│   └── <slug>.md    # definition, key_papers, maturity
│
├── foundations/     # Базовые концепты предметной области (gowiki prefill)
│   └── <slug>.md    # stable концепты, на которые ссылаются статьи
│
├── methods/         # Алгоритмы и методы
│   └── <slug>.md    # description, key_papers
│
├── topics/          # Навигационные хабы (gowiki init)
│   └── <slug>.md    # обзор топика, ссылки на все релевантные страницы
│
├── Summary/         # Прозаические обзоры области (gowiki init)
│   └── <slug>-overview.md
│
├── ideas/           # Исследовательские идеи (gowiki ideate)
│   └── <slug>.md    # hypothesis, novelty, open_questions
│
├── people/          # Авторы статей (importance ≥ 4)
│   └── <slug>.md    # bio, notable_works
│
├── graph/
│   ├── edges.jsonl      # Семантические рёбра графа
│   └── citations.jsonl  # Библиографические ссылки (Semantic Scholar)
│
├── index.md         # Автогенерируемый индекс wiki
└── log.md           # Лог операций
```

Исходные данные (не часть wiki):

```
raw/
├── discovered/      # JSON shortlists из gowiki discover
└── papers/          # Скачанные PDF
```

---

## Граф знаний

Граф хранится в `wiki/graph/edges.jsonl`. Каждая строка — одно ребро:

```json
{"from": "papers/foo", "to": "concepts/bar", "type": "uses_concept", "confidence": "high", "evidence": "..."}
```

### Типы рёбер

| Тип | От → До | Когда создаётся |
|---|---|---|
| `builds_on` | papers → papers | citation из Semantic Scholar |
| `same_problem_as` | papers ↔ papers | LLM при ingest |
| `similar_method_to` | papers ↔ papers | LLM при ingest |
| `challenges` | papers → papers | LLM при ingest |
| `uses_concept` | papers → concepts | LLM при ingest |
| `introduces_concept` | papers → concepts | LLM при ingest |
| `extends_concept` | papers → concepts | LLM при ingest |
| `critiques_concept` | papers → concepts | LLM при ingest |
| `uses_method` | papers → methods | при создании methods/ страниц |
| `derived_from` | papers → foundations | концепт совпал с foundation |
| `builds_on` | papers → people | автор статьи (importance ≥ 4) |
| `builds_on` | topics → papers/concepts | при gowiki init |
| `builds_on` | ideas → papers | при gowiki ideate |
| `derived_from` | ideas → concepts/topics | при gowiki ideate |

### Obsidian wikilinks

Каждая страница в `wiki/papers/` содержит секцию `## Relations` с `[[wikilinks]]` — Obsidian Graph View подхватывает их автоматически:

```markdown
## Relations

- [[transformer-xl]] (builds_on)
- [[bert]] ← (builds_on)
- [[attention-mechanism]] (derived_from)
```

Для инжекции wikilinks в существующие страницы без повторного ingest:

```bash
python inject_wikilinks.py
```

---

## Obsidian

1. Открой Obsidian → **Open folder as vault** → выбери папку `wiki/`
2. **Ctrl+G** — Graph View со всеми связями
3. **Ctrl+Shift+G** — Local graph для конкретной страницы

Рекомендуемые плагины:

| Плагин | Зачем |
|---|---|
| **Dataview** | SQL-запросы по frontmatter: `TABLE title, importance FROM "papers" SORT importance DESC` |
| **Graph Analysis** | Метрики графа (centrality, clustering) |
| **Kanban** | Статусы идей как доска |

Группировка в Graph View: Settings → Groups → Add group → `path:papers` → цвет.

---

## Токеномика

Оценка для 5 статей с полным PDF текстом (модель: `google/gemini-3-flash-preview`):

| Операция | Input токены | Output токены | Итого / статью |
|---|---|---|---|
| ingest (PDF → страница) | ~6 000 | ~2 000 | ~8 000 |
| ingest (concepts + edges) | ~2 500 | ~1 200 | ~3 700 |
| Semantic Scholar | REST API (0) | — | 0 |
| ask (вопрос) | ~8 000 | ~600 | ~8 600 |
| discover (arXiv) | ~1 500 | ~800 | ~2 300 |

**5 статей: ~58 500 токенов**

Для сравнения — AutoSci (Claude Sonnet): ~75 000 токенов на 5 статей (~22% экономия).

---

## Архитектура

```
src/gowiki/
├── cli.py                    # Typer CLI — точки входа команд
├── commands/
│   └── phase1.py             # Вся бизнес-логика команд
├── llm/
│   └── adapter.py            # ChatOpenAI через Cloud.ru
├── agent/
│   ├── prompt_assembler.py   # Сборка сообщений + runtime contract
│   ├── safe_write.py         # Атомарная запись с аудит-трейлом
│   ├── skill_loader.py       # Загрузка skill-файлов из skills/
│   └── plan_apply.py         # Plan/apply для gowiki edit
└── tools/
    ├── research_wiki.py      # Детерминированный движок: slug, add-edge, rebuild-index
    └── lint.py               # Линтер схемы

runtime/
├── schema/
│   ├── entities.yaml         # Контракт полей для каждого типа сущности
│   ├── edges.yaml            # Контракт типов рёбер (endpoints, direction)
│   └── conventions.yaml      # Соглашения по именованию и хранению
└── policy/
    └── writers.yaml          # Политики записи

skills/                       # Skill-файлы (системные промпты для каждой команды)
├── ingest/SKILL.md
├── discover/SKILL.md
├── ask/SKILL.md
├── init/SKILL.md
├── ideate/SKILL.md
├── edit/SKILL.md
├── prefill/
│   ├── SKILL.md
│   └── foundations-catalog.yaml
└── check/SKILL.md
```

### Принципы

- **Детерминизм** — LLM возвращает JSON, Python выполняет. Нет автономных действий агента.
- **File-first** — всё хранится как читаемые Markdown файлы, нет БД.
- **Дедупликация** — slug-based на всех уровнях (статьи, концепты, рёбра).
- **Graceful degradation** — Semantic Scholar недоступен → продолжаем без него; PDF нет → используем abstract.

---

## Быстрый старт

```bash
# 1. Заполнить foundations
gowiki prefill "process mining"

# 2. Найти статьи + скачать PDF
gowiki discover "process mining conformance checking" --limit 10

# 3. Проанализировать и построить граф
gowiki ingest raw/discovered/arxiv-*.json

# 4. Создать обзор области
gowiki init "process mining"

# 5. Задать вопрос
gowiki ask "What are the open problems in conformance checking?"

# 6. Сгенерировать идеи
gowiki ideate "process mining" --limit 5

# 7. Проверить wiki на ошибки
gowiki check
```

---

## Лицензия

MIT

## LLM provider

Any OpenAI-compatible endpoint works:

| Provider | LLM_BASE_URL | Model |
|----------|--------------|-------|
| Google AI Studio | `https://generativelanguage.googleapis.com/v1beta/openai` | `gemini-2.0-flash` |
| Cloud.ru | `https://api.cloud.ru/ai/inference/v1` | per Cloud.ru catalog |
| OpenAI | `https://api.openai.com/v1` | `gpt-4o-mini` |

## Credits

Based on [AutoSci / OmegaWiki](https://github.com/skyllwt/AutoSci) by DAIR Lab, Peking University. MIT License.

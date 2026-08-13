"""LLM adapter — LangChain ChatOpenAI через Cloud.ru Foundation Models.

Все LLM-вызовы в gowiki идут через этот модуль. Адаптер:
- Загружает credentials из .env через tools/_env.py
- Отдаёт синхронный chat() и асинхронный achat()
- Экспонирует get_llm() / get_async_llm() — кешированные ChatOpenAI инстансы
- Реализует extract_json() с fallback-парсингом
- Совместим со стандартным стеком: ChatOpenAI(base_url=..., api_key=..., model=...)

Переменные окружения (все в .env):
  CLOUD_LLM_ACCESS_KEY   — токен Cloud.ru (обязательный)
  LLM_BASE_URL           — https://foundation-models.api.cloud.ru/v1 (по умолчанию)
  LLM_MODEL              — google/gemini-3-flash-preview (по умолчанию)
  LLM_MAX_TOKENS         — 4000 (по умолчанию)
  LLM_TEMPERATURE        — 0.3 (по умолчанию)
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
from functools import lru_cache
from pathlib import Path
from typing import Any

# Добавляем tools/ в sys.path чтобы _env.py загрузил .env
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
try:
    import _env  # noqa: F401 — side-effect: грузит .env в os.environ
except ImportError:
    pass

try:
    from langchain_openai import ChatOpenAI
except ImportError as e:
    raise ImportError(
        "langchain-openai required: pip install langchain-openai>=0.1"
    ) from e


# ---------------------------------------------------------------------------
# Defaults
# ---------------------------------------------------------------------------

_DEFAULT_BASE_URL = "https://foundation-models.api.cloud.ru/v1"
_DEFAULT_MODEL = "google/gemini-3-flash-preview"
_DEFAULT_MAX_TOKENS = 4000
_DEFAULT_TEMPERATURE = 0.3


def _get_api_key() -> str:
    key = os.environ.get("CLOUD_LLM_ACCESS_KEY", "").strip()
    if not key:
        raise EnvironmentError(
            "CLOUD_LLM_ACCESS_KEY не задан в .env\n"
            "Запусти `gowiki doctor` для диагностики."
        )
    return key


def _get_base_url() -> str:
    return os.environ.get("LLM_BASE_URL", _DEFAULT_BASE_URL).strip().rstrip("/")


def _get_model() -> str:
    return os.environ.get("LLM_MODEL", _DEFAULT_MODEL).strip()


def _get_max_tokens() -> int:
    return int(os.environ.get("LLM_MAX_TOKENS", _DEFAULT_MAX_TOKENS))


def _get_temperature() -> float:
    return float(os.environ.get("LLM_TEMPERATURE", _DEFAULT_TEMPERATURE))


# ---------------------------------------------------------------------------
# Cached LLM instances (один инстанс на процесс, как в твоём коде)
# ---------------------------------------------------------------------------

@lru_cache(maxsize=1)
def get_llm(
    model: str | None = None,
    max_tokens: int | None = None,
    temperature: float | None = None,
) -> ChatOpenAI:
    """Возвращает кешированный синхронный ChatOpenAI инстанс."""
    return ChatOpenAI(
        model=model or _get_model(),
        max_tokens=max_tokens or _get_max_tokens(),
        temperature=temperature or _get_temperature(),
        base_url=_get_base_url(),
        api_key=_get_api_key(),
    )


@lru_cache(maxsize=1)
def get_async_llm(
    model: str | None = None,
    max_tokens: int | None = None,
    temperature: float | None = None,
) -> ChatOpenAI:
    """Возвращает кешированный ChatOpenAI инстанс для async вызовов.

    LangChain ChatOpenAI поддерживает ainvoke() нативно — отдельный
    AsyncOpenAI не нужен.
    """
    return ChatOpenAI(
        model=model or _get_model(),
        max_tokens=max_tokens or _get_max_tokens(),
        temperature=temperature or _get_temperature(),
        base_url=_get_base_url(),
        api_key=_get_api_key(),
    )


# ---------------------------------------------------------------------------
# chat() / achat() — публичный интерфейс для всех команд gowiki
# ---------------------------------------------------------------------------

def chat(
    messages: list[dict[str, str]],
    *,
    model: str | None = None,
    temperature: float | None = None,
    max_tokens: int | None = None,
    json_mode: bool = False,
    retries: int = 3,
    timeout: float = 120.0,
) -> str:
    """Синхронный LLM-вызов. Возвращает текст ответа.

    Args:
        messages:    список dict {"role": "system"|"user"|"assistant", "content": "..."}
        json_mode:   если True — добавляет в system prompt инструкцию вернуть только JSON
        retries:     количество попыток при ошибках rate-limit / 5xx
        timeout:     таймаут одного вызова в секундах
    """
    # Если json_mode — усиливаем system prompt
    msgs = _inject_json_instruction(messages) if json_mode else messages
    lc_messages = _to_langchain_messages(msgs)
    # print(repr(lc_messages))

    llm = get_llm(
        model=model,
        max_tokens=max_tokens or _get_max_tokens(),
        temperature=temperature or _get_temperature(),
    )

    delay = 2.0
    last_exc: Exception | None = None
    for attempt in range(retries):
        try:
            resp = llm.invoke(lc_messages, config={"timeout": timeout})
            # print(resp)
            return resp.content or ""
        except Exception as exc:
            last_exc = exc
            err_str = str(exc).lower()
            # print(repr(exc))
            # Retry on rate-limit or server errors
            if "rate" in err_str or "429" in err_str or "5" in err_str[:3]:
                time.sleep(delay * (2 ** attempt))
            elif attempt < retries - 1:
                time.sleep(delay)
            else:
                break
    raise RuntimeError(
        f"LLM вызов завершился ошибкой после {retries} попыток: {last_exc}"
    ) from last_exc


async def achat(
    messages: list[dict[str, str]],
    *,
    model: str | None = None,
    temperature: float | None = None,
    max_tokens: int | None = None,
    json_mode: bool = False,
    timeout: float = 120.0,
) -> str:
    """Асинхронный LLM-вызов."""
    msgs = _inject_json_instruction(messages) if json_mode else messages
    lc_messages = _to_langchain_messages(msgs)

    llm = get_async_llm(
        model=model,
        max_tokens=max_tokens or _get_max_tokens(),
        temperature=temperature or _get_temperature(),
    )
    resp = await llm.ainvoke(lc_messages, config={"timeout": timeout})
    return resp.content or ""


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _to_langchain_messages(messages: list[dict[str, str]]) -> list:
    """Конвертирует OpenAI-style dict messages в LangChain message объекты."""
    from langchain_core.messages import SystemMessage, HumanMessage, AIMessage

    result = []
    for m in messages:
        role = m.get("role", "user")
        content = m.get("content", "")
        if role == "system":
            result.append(SystemMessage(content=content))
        elif role == "assistant":
            result.append(AIMessage(content=content))
        else:
            result.append(HumanMessage(content=content))
    return result


def _inject_json_instruction(messages: list[dict[str, str]]) -> list[dict[str, str]]:
    """Добавляет инструкцию 'ответь только JSON' в последний user-message."""
    msgs = list(messages)
    suffix = "\n\nОТВЕЧАЙ ТОЛЬКО ВАЛИДНЫМ JSON. Никакого текста, никаких markdown-fence. Только JSON."
    # Ищем последний user или system message для инъекции
    for i in range(len(msgs) - 1, -1, -1):
        if msgs[i].get("role") in ("user", "system"):
            msgs[i] = {**msgs[i], "content": msgs[i]["content"] + suffix}
            break
    return msgs


def extract_json(text: str) -> Any:
    """Извлекает JSON объект или массив из текста (с fallback-парсингом).

    Порядок попыток:
    1. Прямой json.loads
    2. Извлечение из ```json ... ``` fence
    3. Нахождение первого { } или [ ] блока
    """
    # 1. Прямой парс
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass

    # 2. Markdown fence
    fence = re.search(r"```(?:json)?\s*\n(.*?)```", text, re.DOTALL)
    if fence:
        try:
            return json.loads(fence.group(1).strip())
        except json.JSONDecodeError:
            pass

    # 3. Brace/bracket extraction
    for start_char, end_char in [('{', '}'), ('[', ']')]:
        start = text.find(start_char)
        if start == -1:
            continue
        depth = 0
        for i, ch in enumerate(text[start:], start):
            if ch == start_char:
                depth += 1
            elif ch == end_char:
                depth -= 1
            if depth == 0:
                try:
                    return json.loads(text[start:i + 1])
                except json.JSONDecodeError:
                    break

    raise ValueError(f"Не найден валидный JSON в ответе LLM:\n{text[:500]}")


def count_tokens_estimate(text: str) -> int:
    """Грубая оценка токенов: ~4 символа на токен."""
    return len(text) // 4


def ping() -> bool:
    """Тестовый вызов для проверки connectivity. Возвращает True если OK."""
    try:
        result = chat(
            [{"role": "user", "content": "Reply with exactly: OK"}],
            max_tokens=10,
            retries=1,
            timeout=15.0,
        )
        # print(result)
        return "ok" in result.lower()
    except Exception:
        return False

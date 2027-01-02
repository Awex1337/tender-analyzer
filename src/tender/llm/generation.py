"""Параметры, общие для обычного клиента и родителя контрольного прогона."""

import json
from functools import lru_cache

from tender.llm.prompts import load_prompt

WINDOW = 32768
RESERVE = 1024
# Границы включительно, за последней действует правый предел.
LIMITS = {
    "cells": ([512, 3000], [1024, 2048, 8192]),
    "tz_text": ([512, 3000], [1024, 2048, 8192]),
    "pdf_spec": ([4, 32], [1024, 4096, 16384]),
    "questionnaire": ([], [256]),
    "category": ([4, 16], [256, 512, 1024]),
    "row_kind": ([4, 16], [1024, 2048, 4096]),
    "probe": ([], [256]),
    "other": ([], [1024]),
}


def conditions(provider: str) -> dict:
    """Снимок политики для ключа кэша и протокола, без адресов и текстов."""
    common = dict(version=2, provider=provider, temperature=0, parallel=1,
                  format="json_schema", stream=False)
    if provider == "lmstudio":
        return dict(common, thinking="server", context=None)
    return dict(common, context=WINDOW, reserve=RESERVE, thinking="profile:row_kind",
                disabled_by="chat_template_kwargs.enable_thinking", limits={
                    task: [bounds.copy(), caps.copy()] for task, (bounds, caps) in LIMITS.items()
                })


@lru_cache(maxsize=1)
def _systems() -> dict[str, str]:
    common = load_prompt("common") + "\n\n"
    return {(("" if task in ("row_kind", "category") else common) + load_prompt(task)): task
            for task in LIMITS if task not in ("other", "probe")}


PROBE_SYSTEM = "Верни только JSON. Выбери число, разрешённое схемой."


def task_for(system: str) -> str:
    if system == PROBE_SYSTEM:
        return "probe"
    return _systems().get(system, "other")


class LimitError(Exception):
    """Пакет требует деления по исходным элементам."""


def generation(provider: str, system: str, user: str, schema: dict, max_chars: int) -> dict:
    if len(system) + len(user) > max_chars:
        raise LimitError("Превышен предел символов запроса.")
    if provider == "lmstudio":
        return {"stream": False}

    task = task_for(system)
    size = len(user)
    if task in ("category", "row_kind", "pdf_spec"):
        size = len(user.splitlines()) - int(task == "pdf_spec")
    bounds, caps = LIMITS[task]
    cap = caps[sum(size > boundary for boundary in bounds)]

    # В штатных запросах на инструкцию со схемой и шаблоном измерено до
    # 1151 токена. Данные оцениваем с запасом по UTF-8, включая текст повтора.
    schema_bytes = len(json.dumps(schema, ensure_ascii=False).encode())
    prefix = 1536 + max(0, schema_bytes - 1024)
    if task == "other":
        prefix += len(system.encode())
    remaining = WINDOW - RESERVE - prefix - len(user.encode())
    if remaining < min(cap, 1024):
        raise LimitError("Недостаточно места в контексте модели.")
    result = {"max_tokens": min(remaining, cap), "stream": False}
    if task != "row_kind":
        result["chat_template_kwargs"] = {"enable_thinking": False}
    return result


def error_kind(status: int, text: str) -> str:
    """Не пересылать тело ошибки через канал или в журнал."""
    text = text.lower()
    if status in (400, 413, 422) and ("context" in text or status == 413):
        return "context"
    if status == 502 and "length" in text:
        return "length"
    return "http"

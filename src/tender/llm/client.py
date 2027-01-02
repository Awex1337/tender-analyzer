"""Локальный клиент структурированных ответов с проверкой схемы и кэшем."""

from __future__ import annotations

import hashlib
import json
import socket
import time
from datetime import datetime
from ipaddress import IPv4Address
from pathlib import Path
from secrets import randbelow
from typing import Any

import httpx
from jsonschema import Draft202012Validator
from pydantic import BaseModel

from tender.config import LLMSettings
from tender.llm.batches import LimitState
from tender.llm.generation import (
    PROBE_SYSTEM, RESERVE, WINDOW, LimitError, conditions, error_kind, generation, task_for,
)


class LLMError(Exception):
    """Базовая ошибка клиента LLM."""


class LLMUnavailable(LLMError):
    """Сервер или выбранная модель недоступны."""


class PromptTooLarge(LLMError):
    """Запрос или ответ не поместился в заданные пределы."""

    def __init__(self, message: str = "Запрос не помещается в контекст.") -> None:
        super().__init__(message)
        self.state = LimitState()


class LLMResponseError(LLMError):
    """Сервер вернул ошибку или ответ, не прошедший проверку."""


class _Probe(BaseModel):
    number: int


def _unique(items: list[tuple]) -> dict:
    obj = dict(items)
    if len(obj) != len(items):
        raise ValueError("Повтор поля JSON.")
    return obj


def _json(text: str | bytes) -> Any:
    return json.loads(text, object_pairs_hook=_unique)


def local_base(base: str) -> str:
    """Закрепить соединение за loopback, не полагаясь на DNS."""
    try:
        url = httpx.URL(base)
    except httpx.InvalidURL:
        raise LLMUnavailable("Некорректный адрес локальной модели.") from None
    loopback = str(IPv4Address(socket.INADDR_LOOPBACK))
    if (url.scheme not in ("http", "https") or url.host not in ("localhost", loopback, "::1")
            or url.userinfo or url.query or url.fragment or url.path.rstrip("/") != "/v1"):
        raise LLMUnavailable("Разрешён только локальный сервер модели с путём /v1.")
    return str(url.copy_with(host=loopback if url.host == "localhost" else url.host, path="/v1"))


def listed_model(client: httpx.Client, base: str, model: str, provider: str) -> str:
    """Проверить выбранную модель и загрузку профиля до отправки документов."""
    try:
        response = client.get(f"{base}/models", timeout=5.0)
        if response.status_code != 200:
            raise LLMUnavailable(f"сервер LLM недоступен, код {response.status_code}")
        models = _json(response.content)["data"]
        if not isinstance(models, list):
            raise ValueError
        for item in models:
            if not isinstance(item, dict):
                continue
            name = item.get("id")
            if not isinstance(name, str) or not name or "embed" in name.lower():
                continue
            if model != name and not (provider == "lmstudio" and model == "auto"):
                continue
            if provider == "strata":
                status = item.get("status")
                if isinstance(status, dict):
                    status = status.get("value")
                sizes = [item[k] for k in ("max_model_len", "context_length", "max_context_length")
                         if k in item]
                if status != "loaded" or not sizes or any(v != WINDOW for v in sizes):
                    raise LLMUnavailable("Не подтверждена загрузка Strata 32K.")
            return name
    except (httpx.HTTPError, ValueError, TypeError, KeyError, RecursionError):
        raise LLMUnavailable("сервер LLM недоступен или вернул неверный список моделей.") from None
    raise LLMUnavailable("Выбранная модель не найдена на локальном сервере.")


def probe_schema(number: int) -> dict:
    return {"type": "object", "properties": {"number": {"type": "integer", "enum": [number]}},
            "required": ["number"], "additionalProperties": False}


def request_body(model: str, system: str, user: str, schema: dict) -> dict:
    return {
        "model": model, "temperature": 0,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        "response_format": {"type": "json_schema", "json_schema": {
            "name": "result", "schema": schema, "strict": True,
        }},
    }


def completion(payload: dict, model: str) -> tuple[str, str, dict]:
    """Выделить только полезный текст, причину завершения и числовые счётчики."""
    try:
        if payload["model"] != model:
            raise LLMResponseError("Ответила другая модель.")
        choice, = payload["choices"]
        finish = choice["finish_reason"]
        msg = choice.get("message") or {}
        usage = payload.get("usage") or {}
        details = usage.get("completion_tokens_details") or {}
        counts = dict(prompt_tokens=usage.get("prompt_tokens"),
                      completion_tokens=usage.get("completion_tokens"),
                      reasoning_tokens=details.get("reasoning_tokens"))
        if any(v is not None and (type(v) is not int or v < 0) for v in counts.values()):
            raise ValueError
        return msg.get("content"), finish, counts
    except (ValueError, KeyError, TypeError, AttributeError):
        raise LLMResponseError("Повреждён ответ локального сервера.") from None


def _validated(content: str, schema: dict, model_cls: type[BaseModel]) -> tuple[BaseModel, str]:
    try:
        if not isinstance(content, str) or not content.strip():
            raise ValueError
        data = _json(content)
        if not Draft202012Validator(schema).is_valid(data):
            raise ValueError
        clean = json.dumps(data, ensure_ascii=False, allow_nan=False)
        clean.encode()
        return model_cls.model_validate(data), clean
    except (ValueError, TypeError, RecursionError, OverflowError):
        raise LLMResponseError("Ответ не соответствует JSON-схеме.") from None


class LLMClient:
    """Клиент с общими проверками для CLI, очереди и контрольного замера."""

    def __init__(
        self, base_url: str, model: str, api_key: str | None = None,
        timeout: float = 300, max_chars: int = 40000,
        cache_dir: Path | None = None, log_path: Path | None = None,
        use_cache: bool = True, transport: httpx.BaseTransport | None = None,
        provider: str = "lmstudio",
    ) -> None:
        self.base_url = local_base(base_url)
        self.model = model
        self.provider = provider
        self.resolved_model = None if model == "auto" else model
        self.calls = self.cache_hits = self.probe_calls = 0
        self._http = httpx.Client(
            timeout=httpx.Timeout(timeout, connect=min(timeout, 5)), transport=transport,
            trust_env=False, follow_redirects=False,
            headers={"Authorization": f"Bearer {api_key}"} if api_key else {},
        )
        self.timeout = timeout
        self.max_chars = max_chars
        self.cache_dir = Path(cache_dir) if cache_dir is not None and use_cache else None
        self.log_path = Path(log_path) if log_path is not None else None
        self.use_cache = use_cache
        self._ready = False
        self._timed_out = False

    @classmethod
    def from_settings(
        cls, settings: LLMSettings, cache_dir: Path | None = None, log_path: Path | None = None,
        use_cache: bool = True, transport: httpx.BaseTransport | None = None,
    ) -> LLMClient:
        return cls(settings.base_url, settings.model, timeout=settings.timeout,
                   max_chars=settings.max_chars, provider=settings.provider,
                   cache_dir=cache_dir, log_path=log_path, use_cache=use_cache, transport=transport)

    def close(self) -> None:
        self._http.close()

    def resolve_model(self) -> str:
        if self.resolved_model is None:
            self.resolved_model = listed_model(self._http, self.base_url, self.model, self.provider)
        return self.resolved_model

    def ping(self) -> None:
        """Одна проверка на клиент. Проба вне кэша и счётчиков рабочих вызовов."""
        if self._ready:
            return
        self.resolved_model = listed_model(self._http, self.base_url, self.model, self.provider)
        self.probe()

    def probe(self) -> None:
        """Случайное значение передаётся только в схеме. В контроле список проверяет родитель."""
        number = randbelow(90000) + 10000
        schema = probe_schema(number)
        try:
            body = self._body(self.resolve_model(), PROBE_SYSTEM, "Верни JSON с полем number.", schema)
            self.probe_calls += 1
            text = self._send(body, {}, probe=True)
            result, _ = _validated(text, schema, _Probe)
            if result.number != number:
                raise LLMResponseError
        except LLMError:
            raise LLMUnavailable("Модель не прошла проверку JSON по схеме.") from None
        self._ready = True

    def _body(self, model: str, system: str, user: str, schema: dict) -> dict:
        try:
            params = generation(self.provider, system, user, schema, self.max_chars)
        except LimitError as error:
            raise PromptTooLarge(str(error)) from None
        return {**request_body(model, system, user, schema), **params}

    def _cache_key(self, model: str, system: str, user: str, schema: dict) -> str:
        payload = [self.base_url, conditions(self.provider), self._body(model, system, user, schema)]
        return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()

    def _write_log(self, entry: dict) -> None:
        if self.log_path is not None:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            with self.log_path.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(entry, ensure_ascii=False) + "\n")

    def _send(self, body: dict, entry: dict, *, probe: bool = False) -> str:
        try:
            kwargs = {"timeout": httpx.Timeout(min(self.timeout, 15), connect=min(self.timeout, 5))} if probe else {}
            response = self._http.post(f"{self.base_url}/chat/completions", json=body, **kwargs)
        except httpx.HTTPError as error:
            self._timed_out = isinstance(error, httpx.TimeoutException)
            entry["finish_reason"] = "timeout" if self._timed_out else "transport"
            raise LLMUnavailable("Нет ответа локальной модели.") from None

        entry["http"] = response.status_code
        if not response.is_success:
            kind = error_kind(response.status_code, response.text)
            entry["finish_reason"] = kind
            if kind in ("context", "length"):
                raise PromptTooLarge(f"Превышен лимит модели ({kind}).")
            raise LLMResponseError(f"Сервер LLM вернул код {response.status_code}.")
        try:
            content, finish, counts = completion(_json(response.content), body["model"])
        except (ValueError, RecursionError):
            raise LLMResponseError("Ответ сервера не является JSON.") from None
        entry.update(counts)
        entry["finish_reason"] = finish if finish in ("stop", "length") else "other"
        if finish == "length":
            raise PromptTooLarge("Ответ модели оборван (length).")
        if finish != "stop":
            raise LLMResponseError("Не подтверждено завершение ответа.")
        if self.provider == "strata":
            prompt = counts["prompt_tokens"]
            output = counts["completion_tokens"]
            thinking = counts["reasoning_tokens"]
            if (not prompt or not output or thinking is None or thinking > output
                    or ("chat_template_kwargs" in body and thinking != 0)):
                raise LLMResponseError("Не подтверждены расход токенов или режим Thinking.")
            if output > body["max_tokens"] or prompt + output + RESERVE > WINDOW:
                raise PromptTooLarge("Превышен бюджет токенов.")
        return content

    def extract_json(self, system: str, user: str, schema: dict, model_cls: type[BaseModel]) -> BaseModel:
        """Строгая проверка всего content. Один повтор только при ошибке содержимого."""
        if self._timed_out:
            raise LLMUnavailable("Предыдущий запрос превысил время ожидания.")
        if len(system) + len(user) > self.max_chars:
            raise PromptTooLarge("Превышен предел символов запроса.")
        model = self.resolve_model()
        body = self._body(model, system, user, schema)
        path = None
        if self.cache_dir is not None:
            path = self.cache_dir / (self._cache_key(model, system, user, schema) + ".json")
        for attempt in (1, 2):
            started = time.monotonic()
            entry = dict(time=datetime.now().isoformat(timespec="seconds"), model=model,
                         provider=self.provider, task=task_for(system), attempt=attempt,
                         prompt_chars=sum(len(m["content"]) for m in body["messages"]),
                         response_chars=0, prompt_tokens=None, completion_tokens=None,
                         reasoning_tokens=None, max_tokens=body.get("max_tokens"),
                         thinking="off" if "chat_template_kwargs" in body else "server",
                         timeout=self.timeout, temperature=0, cache_hit=False, success=False,
                         finish_reason="invalid")
            try:
                if attempt == 1 and path is not None and path.is_file():
                    try:
                        cached = _json(path.read_bytes())["content"]
                        result, clean = _validated(cached, schema, model_cls)
                    except (ValueError, TypeError, KeyError, RecursionError, LLMResponseError):
                        pass
                    else:
                        self.cache_hits += 1
                        entry.update(cache_hit=True, success=True, finish_reason="cache",
                                     response_chars=len(clean))
                        return result
                self.calls += 1
                content = self._send(body, entry)
                try:
                    result, clean = _validated(content, schema, model_cls)
                except LLMResponseError:
                    if attempt == 2:
                        raise
                    retry = user + "\n\nПредыдущий ответ не прошёл проверку. Верни JSON строго по схеме."
                    body = self._body(model, system, retry, schema)
                    continue
                if path is not None:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text(json.dumps({"content": clean}, ensure_ascii=False), encoding="utf-8")
                entry.update(success=True, response_chars=len(clean))
                return result
            finally:
                entry["duration_s"] = round(time.monotonic() - started, 3)
                self._write_log(entry)
        raise AssertionError("Исчерпаны попытки")

"""Клиент LLM для извлечения структурированного JSON по схеме.

Клиент работает с любым OpenAI-совместимым эндпоинтом: адреса ``/models`` и
``/chat/completions`` собираются вручную от ``base_url``. Ответы кэшируются на
диске по хешу запроса, а каждый вызов дописывается в JSONL-журнал.
"""

from __future__ import annotations

import hashlib
import json
import time
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx
from pydantic import BaseModel, ValidationError

from tender.config import LLMSettings

__all__ = [
    "LLMClient",
    "LLMError",
    "LLMResponseError",
    "LLMUnavailable",
    "PromptTooLarge",
]

# Имя схемы в ``response_format`` и подсказка для режима без structured output.
_SCHEMA_NAME = "result"
_PLAIN_HINT = "Ответь только JSON по схеме: "

# Сколько символов тела ответа попадает в сообщение об ошибке.
_ERROR_BODY_CHARS = 500
# Сколько символов ошибки попадает в повторный запрос.
_RETRY_ERROR_CHARS = 2000


class LLMError(Exception):
    """Базовая ошибка клиента LLM."""


class LLMUnavailable(LLMError):
    """Сервер LLM недоступен: нет соединения или истёк таймаут."""


class PromptTooLarge(LLMError):
    """Запрос не помещается в лимит символов."""


class LLMResponseError(LLMError):
    """Сервер вернул ошибку или ответ, не прошедший проверку."""


def _cut_json(text: str) -> str | None:
    """Подстрока от первой ``{`` до парной ей ``}`` или ``None``.

    Фигурные скобки внутри строковых литералов JSON не учитываются, обратные
    слэши обрабатываются как экранирование.
    """
    start = text.find("{")
    if start < 0:
        return None

    depth = 0
    in_string = False
    escaped = False
    for index in range(start, len(text)):
        char = text[index]
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return text[start : index + 1]
    return None


class LLMClient:
    """Клиент чат-комплишенов с кэшем ответов и журналом вызовов."""

    def __init__(
        self,
        base_url: str,
        model: str,
        api_key: str = "local",
        timeout: float = 300,
        max_chars: int = 40000,
        cache_dir: Path | None = None,
        log_path: Path | None = None,
        use_cache: bool = True,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.resolved_model: str | None = None if model == "auto" else model
        self.calls = 0
        self.cache_hits = 0
        self._no_response_format = False
        self._http = httpx.Client(
            timeout=timeout,
            transport=transport,
            headers={"Authorization": f"Bearer {api_key}"},
        )
        self.max_chars = max_chars
        self.cache_dir = Path(cache_dir) if cache_dir is not None else None
        self.log_path = Path(log_path) if log_path is not None else None
        self.use_cache = use_cache

    @classmethod
    def from_settings(
        cls,
        settings: LLMSettings,
        cache_dir: Path | None = None,
        log_path: Path | None = None,
        use_cache: bool = True,
        transport: httpx.BaseTransport | None = None,
    ) -> LLMClient:
        """Собрать клиент из настроек, прочитанных :func:`tender.config.llm_settings`."""
        return cls(
            base_url=settings.base_url,
            model=settings.model,
            timeout=settings.timeout,
            max_chars=settings.max_chars,
            cache_dir=cache_dir,
            log_path=log_path,
            use_cache=use_cache,
            transport=transport,
        )

    def close(self) -> None:
        """Закрыть HTTP-клиент."""
        self._http.close()

    def ping(self) -> None:
        """Проверить доступность сервера коротким запросом ``/models``.

        Метод ничего не возвращает и не меняет состояние клиента: имя модели,
        счётчик вызовов и журнал остаются нетронутыми. Нужен для случая, когда
        имя модели задано явно и ``resolve_model()`` не обращается к серверу.

        Raises:
            LLMUnavailable: Сервер не отвечает, истёк таймаут или вернул код,
                отличный от 200.
        """
        try:
            response = self._http.get(f"{self.base_url}/models", timeout=5.0)
        except httpx.TransportError as error:
            raise LLMUnavailable(f"сервер LLM недоступен: {error}") from error

        if response.status_code != 200:
            raise LLMUnavailable(
                f"сервер LLM недоступен: код {response.status_code}"
            )

    def resolve_model(self) -> str:
        """Имя модели для чата: из настроек или первая не-эмбеддинговая с сервера."""
        if self.resolved_model is not None:
            return self.resolved_model

        try:
            response = self._http.get(f"{self.base_url}/models")
        except httpx.TransportError as error:
            raise LLMUnavailable(f"сервер LLM недоступен: {error}") from error

        if response.status_code != 200:
            raise LLMResponseError(
                f"сервер LLM вернул {response.status_code}: "
                f"{response.text[:_ERROR_BODY_CHARS]}"
            )

        try:
            data = response.json().get("data", [])
        except ValueError as error:
            raise LLMResponseError(
                f"сервер LLM вернул не JSON: {response.text[:_ERROR_BODY_CHARS]}"
            ) from error

        for item in data:
            model_id = item.get("id") if isinstance(item, dict) else None
            if isinstance(model_id, str) and "embed" not in model_id.lower():
                self.resolved_model = model_id
                return self.resolved_model

        raise LLMError("сервер LLM не вернул ни одной модели для чата")

    def _cache_key(self, model: str, system: str, user: str, schema: dict) -> str:
        """SHA-256 запроса: модель, тексты промпта и схема."""
        payload = model + system + user + json.dumps(
            schema, ensure_ascii=False, sort_keys=True
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def _cache_path(self, key: str) -> Path | None:
        """Путь к файлу кэша или ``None``, когда каталог кэша не задан."""
        if self.cache_dir is None:
            return None
        return self.cache_dir / f"{key}.json"

    def _read_cache(self, path: Path | None) -> str | None:
        """Сохранённый текст ответа или ``None``, если кэша нет или он битый."""
        if path is None or not path.is_file():
            return None
        try:
            cached = json.loads(path.read_text(encoding="utf-8"))
            content = cached["content"]
        except (ValueError, KeyError, TypeError):
            return None
        return content if isinstance(content, str) else None

    def _write_cache(self, path: Path | None, content: str) -> None:
        """Записать текст ответа в кэш, создавая каталог при необходимости."""
        if path is None:
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps({"content": content}, ensure_ascii=False), encoding="utf-8"
        )

    def _write_log(self, entry: dict[str, Any]) -> None:
        """Дописать одну строку JSON в журнал вызовов."""
        if self.log_path is None:
            return
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        with self.log_path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(entry, ensure_ascii=False) + "\n")

    def _post(self, body: dict[str, Any]) -> httpx.Response:
        """Один POST в ``/chat/completions``; транспортные ошибки — это ``LLMUnavailable``."""
        self.calls += 1
        try:
            return self._http.post(f"{self.base_url}/chat/completions", json=body)
        except httpx.TransportError as error:
            raise LLMUnavailable(f"сервер LLM недоступен: {error}") from error

    def _request_body(
        self, model: str, system: str, user: str, schema: dict
    ) -> dict[str, Any]:
        """Тело запроса: со structured output или с подсказкой в системном сообщении."""
        messages = [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ]
        body: dict[str, Any] = {
            "model": model,
            "temperature": 0,
            "messages": messages,
        }
        if self._no_response_format:
            body["messages"][0]["content"] = (
                system + "\n\n" + _PLAIN_HINT + json.dumps(schema, ensure_ascii=False)
            )
        else:
            body["response_format"] = {
                "type": "json_schema",
                "json_schema": {
                    "name": _SCHEMA_NAME,
                    "schema": schema,
                    "strict": True,
                },
            }
        return body

    def _send(
        self, model: str, system: str, user: str, schema: dict
    ) -> tuple[str, dict[str, Any]]:
        """Отправить запрос и вернуть ``(текст ответа, usage)``.

        Ответ 4xx на запрос со structured output означает, что сервер его не
        поддерживает: клиент один раз повторяет запрос в простом режиме.
        (Текст сообщения об ошибке ниже берётся из последнего ответа.)
        """
        response = self._post(self._request_body(model, system, user, schema))

        if 400 <= response.status_code < 500 and not self._no_response_format:
            self._no_response_format = True
            response = self._post(self._request_body(model, system, user, schema))

        if response.status_code < 200 or response.status_code >= 300:
            raise LLMResponseError(
                f"сервер LLM вернул {response.status_code}: "
                f"{response.text[:_ERROR_BODY_CHARS]}"
            )

        try:
            payload = response.json()
            content = payload["choices"][0]["message"]["content"]
        except (ValueError, KeyError, IndexError, TypeError) as error:
            raise LLMResponseError(
                f"ответ сервера LLM не содержит текста: {response.text[:_ERROR_BODY_CHARS]}"
            ) from error

        usage = payload.get("usage") or {}
        return content, usage

    def _validated(
        self, content: str, model_cls: type[BaseModel]
    ) -> tuple[BaseModel, str]:
        """Вырезать JSON из ответа и проверить его по схеме."""
        cut = _cut_json(content)
        if cut is None:
            raise ValueError("в ответе не найдено JSON")
        try:
            data = json.loads(cut)
        except ValueError as error:
            raise ValueError(f"ответ не является корректным JSON: {error}") from error
        try:
            return model_cls.model_validate(data), cut
        except ValidationError as error:
            raise ValueError(f"ответ не соответствует схеме: {error}") from error

    def extract_json(
        self, system: str, user: str, schema: dict, model_cls: type[BaseModel]
    ) -> BaseModel:
        """Запросить у LLM ответ по схеме и вернуть проверенную модель.

        Args:
            system: Системное сообщение.
            user: Пользовательское сообщение с данными.
            schema: JSON-схема ответа.
            model_cls: Pydantic-модель для проверки ответа.

        Returns:
            Экземпляр ``model_cls``, собранный из ответа модели.

        Raises:
            PromptTooLarge: Промпт длиннее ``max_chars``.
            LLMUnavailable: Сервер недоступен.
            LLMResponseError: Сервер вернул ошибку или невалидный ответ.
        """
        prompt_chars = len(system) + len(user)
        if prompt_chars > self.max_chars:
            raise PromptTooLarge(
                f"запрос {prompt_chars} символов превышает лимит {self.max_chars}"
            )

        model = self.resolve_model()
        key = self._cache_key(model, system, user, schema)
        cache_path = self._cache_path(key)

        started = time.monotonic()
        cache_hit = False

        if self.use_cache:
            cached = self._read_cache(cache_path)
            if cached is not None:
                try:
                    result, _ = self._validated(cached, model_cls)
                except ValueError:
                    pass  # Битый кэш игнорируем и идём к серверу.
                else:
                    self.cache_hits += 1
                    self._write_log(
                        {
                            "time": datetime.now().isoformat(timespec="seconds"),
                            "model": model,
                            "prompt_chars": prompt_chars,
                            "response_chars": len(cached),
                            "prompt_tokens": None,
                            "completion_tokens": None,
                            "duration_s": round(time.monotonic() - started, 3),
                            "cache_hit": True,
                        }
                    )
                    return result

        content, usage = self._send(model, system, user, schema)
        try:
            result, _ = self._validated(content, model_cls)
        except ValueError as error:
            # Один повтор с указанием на ошибку проверки.
            retry_user = (
                user
                + "\n\nПредыдущий ответ не прошёл проверку: "
                + str(error)[:_RETRY_ERROR_CHARS]
                + "\nВерни исправленный JSON строго по схеме."
            )
            content, usage = self._send(model, system, retry_user, schema)
            try:
                result, _ = self._validated(content, model_cls)
            except ValueError as retry_error:
                raise LLMResponseError(
                    f"модель {model} не вернула корректный ответ: {retry_error}"
                ) from retry_error

        # В кэш и журнал идёт сырой ответ модели, а не вырезанный из него JSON.
        self._write_cache(cache_path, content)
        self._write_log(
            {
                "time": datetime.now().isoformat(timespec="seconds"),
                "model": model,
                "prompt_chars": prompt_chars,
                "response_chars": len(content),
                "prompt_tokens": usage.get("prompt_tokens"),
                "completion_tokens": usage.get("completion_tokens"),
                "duration_s": round(time.monotonic() - started, 3),
                "cache_hit": cache_hit,
            }
        )
        return result

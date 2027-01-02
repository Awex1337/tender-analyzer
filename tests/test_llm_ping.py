"""Тесты метода :meth:`tender.llm.client.LLMClient.ping`.

Все ответы сервера заданы синтетическими обработчиками ``httpx.MockTransport``:
реальных запросов к сети нет.
"""

from __future__ import annotations

import json

import httpx
import pytest

from tender.llm.client import LLMClient, LLMUnavailable

_BASE_URL = "http://localhost:1234/v1"


def _client(handler: object) -> LLMClient:
    """Клиент с явно заданным именем модели и фейковым транспортом."""
    return LLMClient(
        base_url=_BASE_URL,
        model="m",
        transport=httpx.MockTransport(handler),  # type: ignore[arg-type]
    )


def _reply(request):
    if request.method == "GET":
        return httpx.Response(200, json={"data": [{"id": "m"}]})
    schema = json.loads(request.content)["response_format"]["json_schema"]["schema"]
    number, = schema["properties"]["number"]["enum"]
    return httpx.Response(200, json={"model": "m", "choices": [
        {"finish_reason": "stop", "message": {"content": json.dumps({"number": number})}}]})


def test_ping_ok_and_requests_models_path() -> None:
    """Ответ 200: исключения нет, запрошен путь ``/v1/models``."""
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.path)
        return _reply(request)

    client = _client(handler)
    try:
        assert client.ping() is None
    finally:
        client.close()

    assert seen == ["/v1/models", "/v1/chat/completions"]


def test_ping_does_not_touch_state() -> None:
    """``ping`` не меняет ``resolved_model`` и счётчик вызовов."""
    client = _client(_reply)
    try:
        client.ping()
    finally:
        client.close()

    assert client.resolved_model == "m"
    assert client.calls == 0


def test_ping_raises_on_503() -> None:
    """Ответ 503: ``LLMUnavailable`` с кодом в тексте."""
    client = _client(lambda request: httpx.Response(503, text="unavailable"))
    try:
        with pytest.raises(LLMUnavailable) as info:
            client.ping()
    finally:
        client.close()

    assert "503" in str(info.value)


def test_ping_raises_on_connect_error() -> None:
    """Отказ соединения: ``LLMUnavailable`` с русским началом текста."""
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    client = _client(handler)
    try:
        with pytest.raises(LLMUnavailable) as info:
            client.ping()
    finally:
        client.close()

    assert str(info.value).startswith("сервер LLM недоступен")


def test_ping_raises_on_read_timeout() -> None:
    """Таймаут чтения тоже превращается в ``LLMUnavailable``."""
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("t", request=request)

    client = _client(handler)
    try:
        with pytest.raises(LLMUnavailable):
            client.ping()
    finally:
        client.close()

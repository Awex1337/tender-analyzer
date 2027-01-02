"""Тесты клиента LLM на ``httpx.MockTransport``: сеть не используется."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import BaseModel

from tender.llm.client import (
    LLMClient,
    LLMError,
    LLMResponseError,
    LLMUnavailable,
    PromptTooLarge,
)

BASE_URL = "http://localhost:1234/v1"

SCHEMA = {"type": "object", "properties": {"value": {"type": "integer"}}}


class Answer(BaseModel):
    value: int


def _chat(content: str) -> dict[str, Any]:
    """Готовый ответ чат-комплишенов с текстом ``content``."""
    return {
        "model": "qwen3-30b",
        "choices": [{"finish_reason": "stop", "message": {"content": content}}],
        "usage": {"prompt_tokens": 10, "completion_tokens": 5},
    }


def _handler(
    requests: list[dict[str, Any]], answers: list[Any]
) -> httpx.MockTransport:
    """Транспорт, который пишет тела запросов и выдаёт ответы по порядку."""

    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(json.loads(request.content))
        answer = answers.pop(0) if answers else _chat(json.dumps({"value": 1}))
        if isinstance(answer, Exception):
            raise answer
        if isinstance(answer, int):
            return httpx.Response(answer, json={"error": "нет structured output"})
        return httpx.Response(200, json=answer)

    return httpx.MockTransport(handle)


def _client(
    requests: list[dict[str, Any]],
    answers: list[Any] | None = None,
    **kwargs: Any,
) -> LLMClient:
    """Клиент с фиксированной моделью и мок-транспортом."""
    kwargs.setdefault("model", "qwen3-30b")
    kwargs.setdefault("transport", _handler(requests, answers or []))
    return LLMClient(BASE_URL, **kwargs)


def test_json_schema_request_and_result() -> None:
    requests: list[dict[str, Any]] = []
    client = _client(requests, [_chat(json.dumps({"value": 1}))])

    result = client.extract_json("система", "пользователь", SCHEMA, Answer)

    assert result.value == 1
    assert client.calls == 1
    body = requests[0]
    assert body["temperature"] == 0
    assert body["response_format"]["type"] == "json_schema"
    assert body["response_format"]["json_schema"]["schema"] == SCHEMA
    assert body["model"] == "qwen3-30b"


@pytest.mark.parametrize("code", [400, 401, 403, 404, 422, 429])
def test_client_error_does_not_disable_schema(code: int) -> None:
    requests = []
    client = _client(requests, [code, _chat('{"value":1}')])
    with pytest.raises(LLMResponseError):
        client.extract_json("система", "пользователь", SCHEMA, Answer)
    assert len(requests) == 1
    assert client.extract_json("система", "пользователь", SCHEMA, Answer).value == 1
    assert all("response_format" in body for body in requests)


def test_no_extraction_of_json_from_other_text() -> None:
    requests = []
    broken = _chat('Вот ответ: {"value":1} готово')
    with pytest.raises(LLMResponseError):
        _client(requests, [broken, broken]).extract_json("s", "u", SCHEMA, Answer)
    assert len(requests) == 2


def test_retry_on_invalid_answer() -> None:
    requests: list[dict[str, Any]] = []
    client = _client(
        requests,
        [_chat(json.dumps({"value": "abc"})), _chat(json.dumps({"value": 1}))],
    )

    result = client.extract_json("система", "пользователь", SCHEMA, Answer)

    assert result.value == 1
    assert client.calls == 2
    assert "Предыдущий ответ не прошёл проверку" in requests[1]["messages"][1]["content"]


def test_retry_failure_raises() -> None:
    requests: list[dict[str, Any]] = []
    client = _client(
        requests,
        [_chat(json.dumps({"value": "abc"})), _chat(json.dumps({"value": "def"}))],
    )

    with pytest.raises(LLMResponseError):
        client.extract_json("система", "пользователь", SCHEMA, Answer)


def test_cache_is_reused_and_can_be_disabled(tmp_path: Path) -> None:
    requests: list[dict[str, Any]] = []
    cache_dir = tmp_path / "cache"
    client = _client(requests, [], cache_dir=cache_dir)

    first = client.extract_json("система", "пользователь", SCHEMA, Answer)
    second = client.extract_json("система", "пользователь", SCHEMA, Answer)

    assert first.value == second.value == 1
    assert len(requests) == 1
    assert client.cache_hits == 1

    other = _client(requests, [], cache_dir=cache_dir, use_cache=False)
    other.extract_json("система", "пользователь", SCHEMA, Answer)
    assert len(requests) == 2


def test_prompt_too_large_sends_nothing() -> None:
    requests: list[dict[str, Any]] = []
    client = _client(requests, [], max_chars=10)

    with pytest.raises(PromptTooLarge):
        client.extract_json("система", "пользователь", SCHEMA, Answer)

    assert requests == []
    assert client.calls == 0


def test_auto_model_resolves_to_first_chat_model() -> None:
    requests: list[dict[str, Any]] = []

    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/models"):
            return httpx.Response(
                200,
                json={"data": [{"id": "text-embedding-nomic"}, {"id": "qwen3-30b"}]},
            )
        requests.append(json.loads(request.content))
        return httpx.Response(200, json=_chat(json.dumps({"value": 1})))

    client = LLMClient(BASE_URL, "auto", transport=httpx.MockTransport(handle))

    assert client.resolve_model() == "qwen3-30b"
    assert client.resolved_model == "qwen3-30b"
    client.extract_json("система", "пользователь", SCHEMA, Answer)
    assert requests[0]["model"] == "qwen3-30b"


def test_no_chat_model_raises() -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": [{"id": "text-embedding-nomic"}]})

    client = LLMClient(BASE_URL, "auto", transport=httpx.MockTransport(handle))

    with pytest.raises(LLMError):
        client.resolve_model()


def test_unavailable_server() -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("нет связи", request=request)

    client = LLMClient(BASE_URL, "qwen3-30b", transport=httpx.MockTransport(handle))

    with pytest.raises(LLMUnavailable):
        client.extract_json("система", "пользователь", SCHEMA, Answer)


def test_log_records_cache_hit(tmp_path: Path) -> None:
    requests: list[dict[str, Any]] = []
    log_path = tmp_path / "logs" / "llm.jsonl"
    client = _client(requests, [], cache_dir=tmp_path / "cache", log_path=log_path)

    client.extract_json("система", "пользователь", SCHEMA, Answer)
    client.extract_json("система", "пользователь", SCHEMA, Answer)

    lines = [
        json.loads(line)
        for line in log_path.read_text(encoding="utf-8").splitlines()
        if line
    ]
    assert len(lines) == 2
    assert lines[0]["cache_hit"] is False
    assert lines[1]["cache_hit"] is True
    assert lines[0]["prompt_tokens"] == 10
    assert lines[0]["completion_tokens"] == 5


def test_cached_cell_answer_still_requires_source_quantity(tmp_path: Path) -> None:
    from tender.extract.base import HardCell
    from tender.extract.llm_cells import extract_hard_cells

    requests = []
    cell = HardCell(cell_id="A", text="Профиль длина=6 м; Хомут =2 штуки")
    answer = {"items": [{"cell_id": "A", "positions": [
        {"name": "Профиль", "mark": "длина", "quantity": 6, "unit": "м", "category": None},
        {"name": "Хомут", "quantity": 2, "unit": "штуки", "category": None, "mark": None},
    ]}]}
    first = _client(requests, [_chat(json.dumps(answer))], cache_dir=tmp_path)
    extract_hard_cells([cell], first)
    cached = _client(requests, cache_dir=tmp_path)
    result = extract_hard_cells([cell], cached)
    assert len(requests) == cached.cache_hits == 1
    assert [p.quantity for p in result.positions] == [None, 2]
    assert result.positions[0].flags == ["qty_unverified"]
    assert len(result.warnings) == 1

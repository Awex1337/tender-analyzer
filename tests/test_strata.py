"""Синтетические проверки, без подключения к серверам."""

import json
from dataclasses import replace
from types import SimpleNamespace

import httpx
import pytest

from tender import config
from tender.assemble import classify, works_llm
from tender.assemble.works import JobSplit
from tender.control import launch
from tender.control.files import ControlError
from tender.extract import llm_cells, pdf_spec, questionnaire, tz_text
from tender.extract.base import HardCell
from tender.llm.client import (
    LLMClient, LLMResponseError, LLMUnavailable, PromptTooLarge, request_body,
)
from tender.llm.generation import PROBE_SYSTEM, generation
from tender.llm.prompts import load_prompt
from tender.pdf.table import RawTable
from tender.schema import Category, Position

SETTINGS = config.server_defaults("strata")
MODEL = SETTINGS.model
MODEL_INFO = dict(id=MODEL, status={"value": "loaded"}, context_length=32768)
SCHEMA = questionnaire.QUESTIONNAIRE_SCHEMA
OK = '{"name":"Стенд","quantity":3}'


def response(content=OK, *, finish="stop", model=MODEL, thinking=0, prompt=200, generated=20):
    return httpx.Response(200, json=dict(
        model=model, choices=[dict(message=dict(content=content, reasoning_content="СКРЫТО"),
                                   finish_reason=finish)],
        usage=dict(prompt_tokens=prompt, completion_tokens=generated,
                   completion_tokens_details=dict(reasoning_tokens=thinking))))


def make(handler, **options):
    return LLMClient.from_settings(SETTINGS, transport=httpx.MockTransport(handler), **options)


def ask(client):
    return client.extract_json("Задание", "Вход", SCHEMA, questionnaire.QuestionAnswer)


@pytest.mark.parametrize("info", [{}, dict(MODEL_INFO, id="другая"),
                                  dict(MODEL_INFO, status="loading"),
                                  dict(MODEL_INFO, context_length=8192), dict(id=MODEL)])
def test_wrong_profile_never_receives_text(info):
    def handle(req):
        assert req.method == "GET"
        return httpx.Response(200, json={"data": [info]})

    with pytest.raises(LLMUnavailable):
        make(handle).ping()


@pytest.mark.parametrize("wrong", [False, True])
def test_probe_requires_number_from_schema_and_bypasses_cache(tmp_path, wrong):
    def handle(req):
        if req.method == "GET":
            return httpx.Response(200, json={"data": [{"id": "other"}, MODEL_INFO]})
        assert req.extensions["timeout"]["read"] == 15
        body = json.loads(req.content)
        assert body["model"] == MODEL and body["temperature"] == 0
        assert body["messages"][0]["content"] == PROBE_SYSTEM
        assert body["chat_template_kwargs"] == {"enable_thinking": False}
        number, = body["response_format"]["json_schema"]["schema"]["properties"]["number"]["enum"]
        assert str(number) not in str(body["messages"])
        return response(json.dumps({"number": number + int(wrong)}))

    client = make(handle, cache_dir=tmp_path, log_path=tmp_path / "log")
    if wrong:
        with pytest.raises(LLMUnavailable):
            client.ping()
    else:
        client.ping()
        client.ping()
    assert client.probe_calls == 1 and not client.calls
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("text", [None, "", " ", "{}", "bad", OK+"!", OK+OK, "[]",
                                  '{"name":"X","quantity":1,"quantity":2}',
                                  '{"name":"X","quantity":NaN}',
                                  '{"name":"X","quantity":1,"extra":2}'])
def test_bad_content_is_not_cached_or_logged(tmp_path, text):
    log = tmp_path / "log"
    client = make(lambda req: response(text), cache_dir=tmp_path, log_path=log)
    with pytest.raises(LLMResponseError):
        ask(client)
    assert not list(tmp_path.glob("*.json"))
    assert "СКРЫТО" not in log.read_text()
    assert len(log.read_text().splitlines()) == 2


@pytest.mark.parametrize("kwargs,error", [
    ({"finish": "length"}, PromptTooLarge), ({"finish": None}, LLMResponseError),
    ({"finish": "tool_calls"}, LLMResponseError), ({"model": "other"}, LLMResponseError),
    ({"thinking": 1}, LLMResponseError), ({"thinking": None}, LLMResponseError),
    ({"prompt": 32600}, PromptTooLarge), ({"generated": 2000}, PromptTooLarge),
])
def test_complete_json_cannot_hide_failure(tmp_path, kwargs, error):
    client = make(lambda req: response(**kwargs), cache_dir=tmp_path)
    with pytest.raises(error):
        ask(client)
    assert not list(tmp_path.iterdir()) and client.calls == 1


@pytest.mark.parametrize("code,text", [(400,"context overflow"), (502,"length"), (413,"limit")])
def test_server_limits_are_not_schema_failures(code, text):
    client = make(lambda req: httpx.Response(code, text=text))
    with pytest.raises(PromptTooLarge):
        ask(client)
    assert client.calls == 1


def test_timeout_stops_more_generation():
    def timeout(req):
        raise httpx.ReadTimeout("Сбой")

    client = make(timeout)
    for _ in range(2):
        with pytest.raises(LLMUnavailable):
            ask(client)
    assert client.calls == 1


def test_no_proxy_no_redirect(monkeypatch):
    monkeypatch.setenv("HTTP_PROXY", "invalid")
    with launch.local_model() as local:
        assert not local.trust_env and not local.follow_redirects
    for base in ("https://example.invalid/v1", "http://localhost@outside.invalid/v1",
                 "http://localhost/v1/other", "http://localhost/v1?redirect=1"):
        with pytest.raises(LLMUnavailable):
            LLMClient(base, MODEL)


def test_separate_providers_ports_models_and_disabled_cache(tmp_path):
    def handle(req):
        body = json.loads(req.content)
        return response(model=body["model"])

    for i, setting in enumerate((
        SETTINGS, replace(SETTINGS, provider="lmstudio"), replace(SETTINGS, model="demo"),
        replace(SETTINGS, base_url="http://localhost:8123/v1"),
    ), start=1):
        client = LLMClient.from_settings(setting, cache_dir=tmp_path, transport=httpx.MockTransport(handle))
        assert ask(client) == ask(client)
        assert client.calls == client.cache_hits == 1
        assert len(list(tmp_path.glob("*.json"))) == i
    for file in tmp_path.iterdir():
        assert "СКРЫТО" not in file.read_text()
        assert set(json.loads(file.read_text())) == {"content"}
    client = make(handle, cache_dir=tmp_path / "new", use_cache=False)
    ask(client)
    assert not (tmp_path / "new").exists()


def test_retry_budget_checked_and_each_attempt_logged(tmp_path):
    log = tmp_path / "attempts"
    bodies = []

    def handle(req):
        bodies.append(json.loads(req.content))
        return response(OK if len(bodies) > 1 else "СКРЫТО")

    client = make(handle, log_path=log)
    assert ask(client).quantity == 3
    assert "СКРЫТО" not in str(bodies) + log.read_text()
    assert [json.loads(line)["success"] for line in log.read_text().splitlines()] == [False, True]
    bodies.clear()
    client.max_chars = 15
    with pytest.raises(PromptTooLarge):
        ask(client)
    assert len(bodies) == 1


@pytest.mark.parametrize("task,sizes,caps", [
    ("cells", [512,513,3001], [1024,2048,8192]),
    ("tz_text", [512,3000,3001], [1024,2048,8192]),
    ("pdf_spec", [4,32,33], [1024,4096,16384]),
    ("category", [4,16,40], [256,512,1024]),
    ("row_kind", [4,16,40], [1024,2048,4096]),
    ("questionnaire", [10,1000,6000], [256,256,256]),
])
def test_policy_thresholds_and_mixed_thinking(task, sizes, caps):
    system = load_prompt(task)
    if task not in ("row_kind", "category"):
        system = load_prompt("common") + "\n\n" + system
    for n, cap in zip(sizes, caps, strict=True):
        user = "я" * n
        if task in ("row_kind", "category", "pdf_spec"):
            user = "x\n" * (n + int(task == "pdf_spec"))
        settings = generation("strata", system, user, {}, 40000)
        assert settings["max_tokens"] == cap
        assert ("chat_template_kwargs" in settings) == (task != "row_kind")
        assert generation("lmstudio", system, user, {}, 40000) == {"stream": False}


def test_context_overflow_before_http_and_preservation_of_cell():
    client = make(lambda req: pytest.fail("Запрос не должен уйти"))
    cell = HardCell(cell_id="x", text="т" * 17000)
    result = llm_cells.extract_hard_cells([cell], client)
    assert result.unparsed == [cell] and result.warnings and not client.calls


def test_pdf_retries_overlap_and_do_not_duplicate_rows():
    batches = []

    class Echo:
        def extract_json(self, system, user, schema, model_cls):
            ids = [line.split(":")[0] for line in user.splitlines()[1:]]
            batches.append(ids)
            if len(ids) > 4:
                raise PromptTooLarge
            return model_cls(rows=[dict(name="Насос "+i, row_ids=[i]) for i in ids])

    table = RawTable(page=1, header=["Имя", "Кол."], roles={"name":0, "qty":1},
                     rows=[["Насос r"+str(n), "по месту"] for n in range(1,7)], ruled=True)
    parsed = pdf_spec.table_positions(table, pdf_spec.TableContext(doc_path="x",page=1,table_no=1), Echo())
    assert len(batches) == 3 and batches[1][-2:] == batches[2][:2]
    assert [p.sources[0].row for p in parsed.positions] == list(range(1,7))


def test_tz_limit_keeps_whole_fragment():
    client = make(lambda req: response(finish="length"))
    chunks = [tz_text.Chunk(id=f"c{i}", text=f"Поставка {i}", first_par=i, par_range=(i,i))
              for i in (1, 2)]
    rows, warnings = [], []
    tz_text._extract_positions(chunks, SimpleNamespace(path="demo"), client,
                               dict(llm_calls=0), warnings, rows)
    assert [(r.text, r.row) for r in rows] == [(c.text, c.first_par) for c in chunks]
    assert all(r.reason for r in rows) and len(warnings) == 2


def test_classification_split_keeps_ids_and_quantities():
    class Step:
        def extract_json(self, system, user, schema, model_cls):
            if len(user.splitlines()) > 1:
                raise PromptTooLarge
            assert user.startswith("1.")
            if model_cls is classify.CategoryResponse:
                return model_cls(items=[dict(id=1, category="equipment" if "Альфа" in user else "material")])
            return model_cls(items=[dict(id=1, kind="work" if "Бета" in user else "material")])

    rows = [Position(name="Альфа", quantity=5), Position(name="Бета", quantity=6)]
    classify.classify_positions(rows, Step())
    assert [p.category for p in rows] == [Category.EQUIPMENT, Category.MATERIAL]
    split = JobSplit(supply=rows, unclear=rows)
    works_llm.ask_kinds(split, Step(), [])
    assert [p.quantity for p in split.supply] == [5]
    assert [p.quantity for p in split.jobs] == [6]


@pytest.mark.parametrize("extra", ["max_tokens", "stream", "tools", "headers", "url", "chat_template_kwargs"])
def test_worker_cannot_supply_extra_fields(extra):
    body = request_body(MODEL, "system", "user", SCHEMA)
    with pytest.raises(ControlError):
        launch._answer(None, {**body, extra: True}, MODEL)


def test_parent_sets_generation_and_sanitizes_errors():
    def handle(req):
        body = json.loads(req.content)
        assert body["max_tokens"] == 1024 and "chat_template_kwargs" not in body
        assert req.url.path == "/v1/chat/completions"
        return httpx.Response(502, text="СКРЫТО length")

    with httpx.Client(base_url=SETTINGS.base_url, transport=httpx.MockTransport(handle)) as http:
        reply = launch._answer(http, request_body(MODEL, load_prompt("row_kind"), "1. Имя", {}), MODEL)
    assert reply == {"status": 502, "body": "length"}


def test_ocr_cache_key_does_not_follow_provider(monkeypatch, tmp_path):
    from tender.pdf.ocr import CachedOcr

    def key():
        return CachedOcr(SimpleNamespace(name="tesseract"), tmp_path, config.ocr_settings()).cache_path("x", 1)

    monkeypatch.delenv("TENDER_OCR_BASE", raising=False)
    initial = key()
    monkeypatch.setenv(config.LLM_PROVIDER_ENV_VAR, "lmstudio")
    monkeypatch.setenv(config.LLM_BASE_ENV_VAR, "http://localhost:9000/v1")
    assert key() == initial


def test_control_parent_checks_model_before_probe():
    def handle(req):
        assert req.method == "GET"
        return httpx.Response(200, json={"data": [dict(MODEL_INFO, id="other")]})

    with httpx.Client(base_url=SETTINGS.base_url, transport=httpx.MockTransport(handle)) as http:
        reply = launch._answer(http, request_body(MODEL, PROBE_SYSTEM, "request", {}), MODEL)
        assert not reply["status"]


def test_cache_key_includes_policy(monkeypatch):
    from tender.llm.generation import LIMITS

    client = make(lambda req: pytest.fail("Лишний HTTP"))
    first = client._cache_key(MODEL, "a", "bc", SCHEMA)
    assert first != client._cache_key(MODEL, "ab", "c", SCHEMA)
    monkeypatch.setitem(LIMITS, "other", ([], [512]))
    assert first != client._cache_key(MODEL, "a", "bc", SCHEMA)


def test_batch_split_keeps_unsent_cells_when_model_disconnects():
    data = [HardCell(cell_id=str(i), text="Винты") for i in range(4)]
    replies = iter([response(finish="length"), response(finish="length")])

    def handle(req):
        current = next(replies, None)
        if current is None:
            raise httpx.ConnectError("отключение")
        return current

    result = llm_cells.extract_hard_cells(data, make(handle))
    assert result.unparsed == data and result.calls == 3

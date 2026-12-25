"""Вопросы к модели и разбор её ответов."""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from pathlib import Path

from pydantic import BaseModel

from tender.llm.client import LLMClient, LLMError, LLMUnavailable
from tender.schema import Position

from .candidates import short
from .data import (
    Answers,
    PartAnswer,
    PartQuestion,
    Passport,
    Probe,
    ProbeTender,
    Row,
    TenderAnswers,
    TwinAnswer,
    TwinQuestion,
)
from .guard import check_parts, join_twins

_PROMPTS = Path(__file__).parent / "prompts"
ALONE = "-"


class _TwinItem(BaseModel):
    id: str
    why: str
    answer: str


class _TwinReply(BaseModel):
    items: list[_TwinItem]


class _PartItem(BaseModel):
    id: str
    of: str


class _PartReply(BaseModel):
    about: str
    items: list[_PartItem]


def _object(**fields: dict) -> dict:
    """JSON-схема объекта, где все поля обязательны."""
    return {
        "type": "object",
        "properties": fields,
        "required": list(fields),
        "additionalProperties": False,
    }


_TEXT = {"type": "string"}
_TEXTS = {"type": "array", "items": _TEXT}
_PASSPORT_SCHEMA = _object(object=_TEXT, work=_TEXT, systems=_TEXTS, existing=_TEXTS)


def _items(count: int, **fields: dict) -> dict:
    """Схема списка ровно из ``count`` ответов."""
    return {"type": "array", "minItems": count, "maxItems": count, "items": _object(**fields)}


def _prompt(name: str) -> str:
    return (_PROMPTS / f"{name}.md").read_text(encoding="utf-8")


def _quantity(position: Position) -> str:
    """Количество и единица словами."""
    if position.quantity is None:
        return "количество не указано"
    return f"{position.quantity:g} {position.unit or ''}".strip()


def describe(row: Row) -> str:
    """Строка перечня для вопроса: название, количество, заголовок и текст документа."""
    position = row.position
    name = position.name
    if position.mark and position.mark not in name:
        name += f", {position.mark}"
    parts = [short(name, 220), _quantity(position)]
    if row.heading:
        parts.append(f"раздел: {short(row.heading, 100)}")
    if position.note:
        parts.append(f"примечание: {short(position.note, 100)}")
    if row.text:
        parts.append(f"в документе: {short(row.text, 200)}")
    if row.place:
        parts.append(f"место: {row.place}")
    return " | ".join(parts)


def _with_passport(passport: Passport | None, question: str) -> str:
    if passport is None:
        return question
    return f"Паспорт объекта\n{passport.text()}\n\n{question}"


def ask_twins(
    client: LLMClient, tender: ProbeTender, question: TwinQuestion, passport: Passport | None
) -> list[TwinAnswer]:
    """Спросить, какие строки говорят о том же изделии, что и строка А."""
    ids = {f"Б{number}": row for number, row in enumerate(question.others, 1)}
    lines = [f"Строка А: {describe(tender.rows[question.row])}", "", "Похожие строки:"]
    lines += [f"{key}: {describe(tender.rows[row])}" for key, row in ids.items()]
    schema = _object(
        items=_items(
            len(ids),
            id={"type": "string", "enum": list(ids)},
            why=_TEXT,
            answer={"type": "string", "enum": ["same", "different", "unsure"]},
        )
    )
    reply = client.extract_json(
        _prompt("twins"), _with_passport(passport, "\n".join(lines)), schema, _TwinReply
    )
    answers = {
        item.id: TwinAnswer(
            row=question.row, other=ids[item.id], answer=item.answer, why=item.why
        )
        for item in reply.items
        if item.id in ids
    }
    return list(answers.values())


def ask_parts(
    client: LLMClient, tender: ProbeTender, question: PartQuestion, passport: Passport | None
) -> list[PartAnswer]:
    """Спросить, какие строки таблицы — части изделия и какого."""
    ids = {f"С{number}": row for number, row in enumerate(question.rows, 1)}
    headings = {f"З{number}": text for number, text in enumerate(question.headings, 1)}
    lines = ["Заголовки:"] if headings else []
    lines += [f"{key}: {short(text, 200)}" for key, text in headings.items()]
    lines += ["", "Строки таблицы:"]
    lines += [f"{key}: {describe(tender.rows[row])}" for key, row in ids.items()]
    schema = _object(
        about=_TEXT,
        items=_items(
            len(ids),
            id={"type": "string", "enum": list(ids)},
            of={"type": "string", "enum": [ALONE, *headings, *ids]},
        ),
    )
    reply = client.extract_json(
        _prompt("parts"), _with_passport(passport, "\n".join(lines)), schema, _PartReply
    )
    answers = {
        item.id: PartAnswer(
            row=ids[item.id],
            product_row=ids.get(item.of),
            product_heading=headings.get(item.of),
        )
        for item in reply.items
        if item.id in ids
    }
    return list(answers.values())


def _log_seconds(path: Path) -> float:
    """Сколько модель работала по журналу, с прошлыми запусками; ответы из кэша не считаются."""
    if not path.is_file():
        return 0
    entries = map(json.loads, path.read_text(encoding="utf-8").splitlines())
    return sum(entry["duration_s"] for entry in entries if not entry["cache_hit"])


def ask_tender(
    client: LLMClient,
    tender: ProbeTender,
    with_passport: bool,
    say: Callable[[str], None],
) -> TenderAnswers:
    """Задать все вопросы по тендеру и проверить ответы кодом."""
    result = TenderAnswers(name=tender.name)
    total = len(tender.twins) + len(tender.parts) + with_passport
    started = time.monotonic()

    def attempt(label: str, call: Callable[[], object]) -> object | None:
        """Один вопрос: сбой ответа записать, при пропавшем сервере остановиться."""
        result.asked += 1
        try:
            return call()
        except LLMUnavailable as error:
            client.ping()  # Сервер жив — значит, вышло время на один вопрос.
            result.failed.append(f"{label}: {error}")
        except LLMError as error:
            result.failed.append(f"{label}: {error}")
        finally:
            if result.asked % 10 == 0 or result.asked == total:
                minutes = (time.monotonic() - started) / 60
                say(f"{tender.name}: {result.asked} из {total}, {minutes:.1f} мин")
        return None

    if with_passport:
        result.passport = attempt(
            "паспорт",
            lambda: client.extract_json(
                _prompt("passport"), tender.about, _PASSPORT_SCHEMA, Passport
            ),
        )
    for number, twin in enumerate(tender.twins, 1):
        found = attempt(
            f"повторы {number}", lambda: ask_twins(client, tender, twin, result.passport)
        )
        result.twins += found or []
    for number, part in enumerate(tender.parts, 1):
        found = attempt(
            f"состав {number}", lambda: ask_parts(client, tender, part, result.passport)
        )
        result.parts += found or []

    positions = [row.position for row in tender.rows]
    same = [(a.row, a.other) for a in result.twins if a.answer == "same"]
    _, blocked = join_twins(same, positions)
    for answer in result.twins:
        answer.blocked = blocked.get((answer.row, answer.other))
    check_parts(result.parts)
    return result


def ask_all(
    client: LLMClient,
    probe: Probe,
    logs: Path,
    with_passport: bool = True,
    say: Callable[[str], None] = print,
) -> Answers:
    """Пройти все тендеры пробы. Журнал вопросов каждого тендера лежит в папке ``logs``."""
    client.ping()
    answers = Answers(model=client.resolve_model(), with_passport=with_passport, tenders=[])
    for tender in probe.tenders:
        client.log_path = logs / f"{tender.name}.jsonl"
        found = ask_tender(client, tender, with_passport, say)
        found.seconds = _log_seconds(client.log_path)
        answers.tenders.append(found)
    return answers

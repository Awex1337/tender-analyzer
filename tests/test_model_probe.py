"""Проба локальной модели: вопросы, проверка кодом и подсчёт. Все тексты выдуманы."""

from __future__ import annotations

import json
import re

import httpx
import openpyxl
import pytest

from tender.ingest.inventory import DocType, DocumentRecord, Inventory
from tender.llm.client import LLMClient, LLMUnavailable
from tender.schema import Position, SourceRef
from tools.model_probe import passport
from tools.model_probe.__main__ import main
from tools.model_probe.ask import ask_all
from tools.model_probe.candidates import part_questions, twin_questions
from tools.model_probe.data import (
    PartAnswer,
    PartQuestion,
    Probe,
    ProbeTender,
    Row,
    TenderAnswers,
    Truth,
    TwinAnswer,
    TwinQuestion,
    save,
)
from tools.model_probe.guard import check_parts, join_twins, keeper, why_different
from tools.model_probe.prepare import label, read_causes
from tools.model_probe.score import lost_pairs, score_tender, summary, write_details


def _position(name, quantity=None, unit="шт", file="а.pdf", page=1, row=1, **extra) -> Position:
    source = SourceRef(file=file, page=page, table=1, row=row)
    return Position(name=name, quantity=quantity, unit=unit, sources=[source], **extra)


def _row(*args, truth=Truth.MATCHED, item=-1, heading="", **kwargs) -> Row:
    return Row(position=_position(*args, **kwargs), truth=truth, item=item, heading=heading)


# --- проверка кодом ---


@pytest.mark.parametrize(
    ("left", "right", "reason"),
    [
        ("Насос дренажный", "Насос дренажный погружной", None),
        ("Насос НД-40", "Насос дренажный", None),
        ("Насос дренажный НДВ-40", "Насос дренажный КРТ-40", "разные марки"),
        ("Насос НД-40", "Насос НД-60", "разные числа"),
        ("Труба 57х3", "Труба 76х3", "разные размеры"),
        ("Кабель нг(А)-LS 3х4", "Кабель нг(А)-FRLS 3х4", "разное исполнение кабеля"),
    ],
)
def test_different_marks_and_sizes_are_not_joined(left, right, reason):
    assert why_different(_position(left, 1), _position(right, 1)) == reason


def test_third_row_does_not_join_two_different_products():
    positions = [_position("Насос НД-40"), _position("Насос дренажный"), _position("Насос НД-60")]
    groups, blocked = join_twins([(0, 1), (1, 2)], positions)
    assert groups == [{0, 1}]
    assert blocked == {(1, 2): "разные числа"}


def test_row_with_quantity_stays():
    assert keeper({0, 1}, [_position("Насос дренажный погружной"), _position("Насос", 2)]) == 1


def test_product_inside_itself_is_rejected():
    answers = [
        PartAnswer(row=0, product_row=1),
        PartAnswer(row=1, product_row=0),
        PartAnswer(row=2, product_row=2),
        PartAnswer(row=3, product_heading="Рама насоса"),
    ]
    check_parts(answers)
    assert [bool(answer.blocked) for answer in answers] == [True, True, True, False]


# --- вопросы ---


def test_twins_are_sought_only_in_other_documents():
    rows = [
        _row("Насос дренажный погружной", 5),
        _row("Насос дренажный", 5, file="б.pdf"),
        _row("Насос дренажный", 5, page=9),
        _row("Краска фасадная", 5, file="б.pdf"),
    ]
    pairs = {(q.row, other) for q in twin_questions(rows) for other in q.others}
    assert (0, 1) in pairs
    assert (0, 2) not in pairs
    assert (0, 3) not in pairs


def test_word_tables_of_one_file_are_compared():
    rows = [_row("Насос дренажный", 5), _row("Насос дренажный", 5)]
    for number, row in enumerate(rows):
        row.position.sources = [SourceRef(file="в.docx", table=number, row=1)]
    assert twin_questions(rows) == [TwinQuestion(row=0, others=[1])]


def test_long_table_is_split_at_heading_and_keeps_every_row():
    rows = [_row(f"Изделие {n}", 1, row=n, heading="Рама" if n < 15 else "Навес") for n in range(45)]
    questions = part_questions(rows)
    assert [q.rows[0] for q in questions][:2] == [0, 15]
    assert [index for q in questions for index in q.rows] == list(range(45))
    assert max(len(q.rows) for q in questions) <= 20
    assert questions[0].headings == ["Рама"]


# --- верные ответы ---


def _causes(path, *lines):
    book = openpyxl.Workbook()
    sheet = book.active
    sheet.title = "Строки"
    sheet.append(["№", "Тендер", "Причина", "Позиция", "Марка", "Кол-во", "Ед.", "Где", "С чем"])
    for line in lines:
        sheet.append(line)
    book.save(path)


def test_label_reads_cause_and_pair(tmp_path):
    rows = [_row("Насос дренажный", 2.0), _row("Насос", 2.0, file="б.pdf"), _row("Рама", 1.0)]
    path = tmp_path / "разбор.xlsx"
    _causes(
        path,
        [1, "Т", "1б. Повтор", "Насос", None, 2, "шт", "", "строка перечня: Насос дренажный , 2.0 шт"],
        [2, "Другой", "2. Состав", "Рама", None, 1, "шт", "", ""],
    )
    label(rows, [rows[1].position], read_causes(path, "Т"))
    assert [row.truth for row in rows] == [Truth.MATCHED, Truth.TWIN, Truth.MATCHED]
    assert rows[0].item == rows[1].item != rows[2].item


def test_label_refuses_other_list(tmp_path):
    path = tmp_path / "разбор.xlsx"
    _causes(path, [1, "Т", "2. Состав", "Рама", None, 1, "шт", "", ""])
    rows = [_row("Насос", 2.0)]
    with pytest.raises(ValueError, match="разошлись"):
        label(rows, [rows[0].position], read_causes(path, "Т"))


# --- весь прогон на ненастоящей модели ---


def _probe() -> Probe:
    rows = [
        _row("Насос дренажный погружной", 2, item=0),
        _row("Насос дренажный", 2, file="б.pdf", truth=Truth.TWIN, item=0),
        _row("Рама насоса", 1, row=2, item=2),
        _row("Стойка рамы", 4, row=3, truth=Truth.PART, item=3),
        _row("Лестница приставная", 1, row=4, item=4),
        _row("Насос дренажный НД-60", 1, file="б.pdf", item=5),
    ]
    book = [rows[i].position.model_copy() for i in (0, 2, 4, 5)]
    return Probe(
        tenders=[
            ProbeTender(
                name="т",
                about="Насосная станция",
                rows=rows,
                book=book,
                twins=[TwinQuestion(row=0, others=[1, 5])],
                parts=[PartQuestion(rows=[0, 2, 3, 4], headings=["Насосная"])],
            )
        ]
    )


def _client(tmp_path, twins, parts, seen=None) -> LLMClient:
    """Модель, которая отвечает заданными словарями «номер → ответ»."""

    def reply(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/models"):
            return httpx.Response(200, json={"data": [{"id": "м"}]})
        user = json.loads(request.content)["messages"][1]["content"]
        if seen is not None:
            seen.append(user)
        if "Строка А:" in user:
            ids = re.findall(r"^(Б\d+):", user, re.MULTILINE)
            content = {"items": [{"id": i, "why": "", "answer": twins[i]} for i in ids]}
        elif "Строки таблицы:" in user:
            ids = re.findall(r"^(С\d+):", user, re.MULTILINE)
            content = {"about": "", "items": [{"id": i, "of": parts.get(i, "-")} for i in ids]}
        else:
            content = {"object": "Станция", "work": "Строят", "systems": ["водоотвод"], "existing": []}
        text = json.dumps(content, ensure_ascii=False)
        return httpx.Response(200, json={"choices": [{"message": {"content": text}}]})

    return LLMClient(
        "http://test/v1", "м", cache_dir=tmp_path / "кэш", transport=httpx.MockTransport(reply)
    )


def test_right_answers_remove_extra_rows_and_lose_nothing(tmp_path):
    seen: list[str] = []
    client = _client(tmp_path, {"Б1": "same", "Б2": "different"}, {"С3": "С2"}, seen)
    probe = _probe()
    answers = ask_all(client, probe, tmp_path / "журнал", say=lambda _: None)
    _, [score] = summary(probe, answers)
    assert (score.twins.removed, score.twins.lost) == (1, 0)
    assert (score.parts.removed, score.parts.lost) == (1, 0)
    assert score.reports["было"].extra == 2
    assert score.reports["укрупнённый"].extra == 0
    assert score.reports["укрупнённый"].recall == 1
    assert "Паспорт объекта" not in seen[0]
    assert all("Объект: Станция" in question for question in seen[1:])


def test_wrong_answers_are_counted_and_marks_guarded(tmp_path):
    client = _client(tmp_path, {"Б1": "different", "Б2": "same"}, {"С4": "З1"})
    probe = _probe()
    probe.tenders[0].rows[0].position.name = "Насос дренажный НД-40"
    probe.tenders[0].book[0].name = "Насос дренажный НД-40"
    answers = ask_all(client, probe, tmp_path / "журнал", say=lambda _: None)
    text, [score] = summary(probe, answers)
    assert answers.tenders[0].twins[1].blocked == "разные числа"
    assert (score.twins.removed, score.twins.lost) == (0, 0)
    assert (score.parts.removed, score.parts.lost) == (0, 1)
    assert score.reports["укрупнённый"].recall == 0.75
    assert "Насос" not in text
    write_details(tmp_path / "п.csv", probe, answers, [score])
    assert len((tmp_path / "п.csv").read_text(encoding="utf-8-sig").splitlines()) == 7


def test_copy_left_instead_of_needed_row_is_counted_as_needed():
    """Нужную строку сменила копия, а копию модель сочла частью: позиция потеряна."""
    rows = [
        _row("Насос", 2, item=0),
        _row("Насос дренажный погружной", 2, file="б.pdf", truth=Truth.TWIN, item=0),
        _row("Рама", 1, item=2),
    ]
    book = [rows[0].position.model_copy(), rows[2].position.model_copy()]
    tender = ProbeTender(name="т", about="", rows=rows, book=book)
    found = TenderAnswers(
        name="т",
        twins=[TwinAnswer(row=0, other=1, answer="same")],
        parts=[PartAnswer(row=1, product_row=2)],
    )
    score = score_tender(tender, found)
    assert score.replaced == {0: 1}
    assert (score.twins.removed, score.twins.lost) == (1, 0)
    assert (score.parts.lost, score.parts.other) == (1, 0)
    assert [(name, p.name) for name, p in lost_pairs(score)] == [("укрупнённый", "Насос")]


def test_report_recounts_saved_answers_without_model(tmp_path, capsys):
    client = _client(tmp_path, {"Б1": "same", "Б2": "different"}, {"С3": "С2"})
    answers = ask_all(client, _probe(), tmp_path / "журнал", say=lambda _: None)
    save(tmp_path / "п.json", _probe())
    folder = tmp_path / "п-с-паспортом"
    folder.mkdir()
    save(folder / "ответы.json", answers)
    assert main(["report", str(tmp_path / "п.json")]) == 0
    assert "УБРАНО ВЕРНО: 1" in capsys.readouterr().out
    assert (folder / "потерянные-пары.csv").is_file()


def test_second_run_takes_answers_from_cache(tmp_path):
    first = _client(tmp_path, {"Б1": "same", "Б2": "different"}, {})
    ask_all(first, _probe(), tmp_path / "журнал", say=lambda _: None)
    second = _client(tmp_path, {}, {})
    ask_all(second, _probe(), tmp_path / "журнал", say=lambda _: None)
    assert (first.calls, second.calls) == (3, 0)


def test_without_passport_it_is_not_asked(tmp_path):
    seen: list[str] = []
    client = _client(tmp_path, {"Б1": "same", "Б2": "same"}, {}, seen)
    answers = ask_all(client, _probe(), tmp_path / "ж", with_passport=False, say=lambda _: None)
    assert answers.tenders[0].passport is None
    assert len(seen) == 2


def test_bad_reply_is_a_failure_and_dead_server_stops(tmp_path):
    def reply(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/models"):
            return httpx.Response(200, json={"data": []})
        return httpx.Response(200, json={"choices": [{"message": {"content": "не знаю"}}]})

    client = LLMClient("http://test/v1", "м", transport=httpx.MockTransport(reply))
    answers = ask_all(client, _probe(), tmp_path, say=lambda _: None)
    assert len(answers.tenders[0].failed) == 3

    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("нет")

    dead = LLMClient("http://test/v1", "м", transport=httpx.MockTransport(refuse))
    with pytest.raises(LLMUnavailable):
        ask_all(dead, _probe(), tmp_path, say=lambda _: None)


# --- текст для паспорта ---


def _record(path, kind):
    return DocumentRecord(
        path=path, ext=".pdf", size=1, sha256=path, doc_type=kind, doc_type_reason="", relevant=True
    )


def test_passport_text_takes_note_and_section_titles_without_stamps(tmp_path, monkeypatch):
    pages = {
        "1.pdf": ["Насосная станция\nРаздел 1. Пояснительная записка", "Взам. инв. № 5\nСтроят станцию"],
        "2.pdf": ["Насосная станция\nРаздел 2. Водоотведение"],
        "3.pdf": ["Раздел 3. Íàñîñíàÿ ñòàíöèÿ âîäîîòâåäåíèÿ è î÷èñòêè"],
        "4.pdf": ["Договор. Раздел 4. Порядок оплаты"],
    }
    for name in pages:
        (tmp_path / name).touch()
    monkeypatch.setattr(passport, "_pdf_pages", lambda path: pages[path.name])
    kinds = [DocType.SPEC_DRAWING, DocType.PROJECT_SECTION, DocType.PROJECT_SECTION]
    records = [_record(name, kind) for name, kind in zip(pages, [*kinds, DocType.PROCUREMENT])]
    inventory = Inventory(tender="т", created_at="2020-01-01T00:00:00", documents=records)
    text = passport.about_tender(inventory, tmp_path)
    assert "Строят станцию" in text
    assert "- 2.pdf: Раздел 2. Водоотведение" in text
    assert "инв" not in text and "Íàñîñ" not in text and "оплаты" not in text
    assert "- 4.pdf" in text

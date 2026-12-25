"""Итог пробы: сколько лишнего убрано верно, сколько нужного потеряно, сколько ушло времени."""

from __future__ import annotations

import csv
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from tender.evaluate import EvalReport, evaluate
from tender.schema import Position, PositionList

from .data import (
    Answers,
    PartAnswer,
    Probe,
    ProbeTender,
    Row,
    TenderAnswers,
    Truth,
    TwinAnswer,
)
from .guard import join_twins, keeper

_SAID = {"same": "одно и то же", "different": "разное", "unsure": "не уверена"}
_TRUTH = {
    Truth.MATCHED: "есть в книге",
    Truth.TWIN: "повтор из другого документа",
    Truth.PART: "состав изделия",
    Truth.SAME_VOLUME: "повтор в том же томе",
    Truth.OTHER_NAME: "в книге записано иначе",
    Truth.NOT_IN_BOOK: "в книге нет",
    Truth.NOT_SUPPLY: "не поставка",
    Truth.UNCLEAR: "не ясно",
}
#: Строки, которые верны сами по себе, хотя с книгой не сошлись.
_VALID = (Truth.OTHER_NAME, Truth.NOT_IN_BOOK, Truth.UNCLEAR)


@dataclass
class Step:
    """Счёт одного вида вопросов: повторы или состав."""

    total: int = 0
    asked: int = 0
    recognised: int = 0
    blocked: int = 0
    removed: int = 0
    products: int = 0
    lost: int = 0
    lost_valid: int = 0
    other: int = 0

    def __add__(self, more: Step) -> Step:
        return Step(*(a + b for a, b in zip(vars(self).values(), vars(more).values())))


@dataclass
class TenderScore:
    """Итог по тендеру: два шага и три сверки с книгой."""

    name: str
    twins: Step
    parts: Step
    reports: dict[str, EvalReport]
    replaced: dict[int, int] = field(default_factory=dict)
    hidden: set[int] = field(default_factory=set)


def _apply_twins(tender: ProbeTender, answers: list[TwinAnswer]) -> dict[int, int]:
    """Какая строка какой заменена."""
    positions = [row.position for row in tender.rows]
    same = [(a.row, a.other) for a in answers if a.answer == "same" and not a.blocked]
    groups, _ = join_twins(same, positions)
    replaced = {}
    for group in groups:
        kept = keeper(group, positions)
        replaced.update({row: kept for row in group if row != kept})
    return replaced


def _score_twins(
    tender: ProbeTender, answers: list[TwinAnswer], replaced: dict[int, int]
) -> Step:
    rows = tender.rows
    same_item = [a for a in answers if rows[a.row].item == rows[a.other].item]
    step = Step()
    for index, row in enumerate(rows):
        if row.truth is not Truth.TWIN:
            continue
        mine = [a for a in same_item if index in (a.row, a.other)]
        said = [a for a in mine if a.answer == "same"]
        step.total += 1
        step.asked += bool(mine)
        step.recognised += bool(said)
        step.blocked += bool(said) and all(a.blocked for a in said)
    for index, kept in replaced.items():
        row, left = rows[index], rows[kept]
        if row.truth is Truth.MATCHED:
            # Нужная строка не потеряна, если осталась её же лишняя копия.
            if row.item == left.item and left.truth is not Truth.MATCHED:
                step.removed += left.truth is Truth.TWIN
                step.other += left.truth is not Truth.TWIN
            else:
                step.lost += 1
        elif row.truth is Truth.TWIN:
            step.removed += 1
        elif row.truth in _VALID and row.item != left.item:
            step.lost_valid += 1
        else:
            step.other += 1
    return step


def _truths(rows: list[Row], replaced: dict[int, int]) -> list[Truth]:
    """Верные ответы после склейки: копия, оставшаяся вместо нужной строки, сама стала нужной."""
    truths = [row.truth for row in rows]
    needed = (Truth.MATCHED, *_VALID)
    for index, kept in replaced.items():
        if rows[index].item != rows[kept].item or rows[index].truth not in needed:
            continue
        if truths[kept] not in needed or rows[index].truth is Truth.MATCHED:
            truths[kept] = rows[index].truth
    return truths


def _score_parts(
    rows: list[Row], answers: list[PartAnswer], hidden: set[int], replaced: dict[int, int]
) -> Step:
    truths = _truths(rows, replaced)
    said = {a.row for a in answers if a.is_part}
    products = {a.product_row for a in answers if a.row in hidden and a.product_row is not None}
    real = {index for index, row in enumerate(rows) if row.truth is Truth.PART}
    return Step(
        total=len(real),
        asked=len(real & {a.row for a in answers}),
        recognised=len(real & said),
        blocked=len(real & {a.row for a in answers if a.is_part and a.blocked}),
        removed=len(real & hidden),
        products=len((real & products) - hidden),
        lost=sum(truths[i] is Truth.MATCHED for i in hidden),
        lost_valid=sum(truths[i] in _VALID for i in hidden),
        other=sum(
            truths[i] in (Truth.TWIN, Truth.SAME_VOLUME, Truth.NOT_SUPPLY) for i in hidden
        ),
    )


def score_tender(tender: ProbeTender, answers: TenderAnswers) -> TenderScore:
    """Применить ответы к копии перечня и сверить её с книгой."""
    replaced = _apply_twins(tender, answers.twins)
    hidden = {
        a.row for a in answers.parts if a.is_part and not a.blocked and a.row not in replaced
    }
    book = PositionList(tender=tender.name, origin="gold", positions=tender.book)

    def report(gone: set[int]) -> EvalReport:
        left: list[Position] = [r.position for i, r in enumerate(tender.rows) if i not in gone]
        return evaluate(book, PositionList(tender=tender.name, origin="pipeline", positions=left))

    return TenderScore(
        name=tender.name,
        twins=_score_twins(tender, answers.twins, replaced),
        parts=_score_parts(tender.rows, answers.parts, hidden, replaced),
        reports={
            "было": report(set()),
            "без повторов": report(set(replaced)),
            "укрупнённый": report(set(replaced) | hidden),
        },
        replaced=replaced,
        hidden=hidden,
    )


def lost_pairs(score: TenderScore) -> list[tuple[str, Position]]:
    """Строки книги, которые сходились с перечнем, а после ответов модели не сходятся."""
    before = {id(position) for position in score.reports["было"].missed}
    found = []
    for name in ("без повторов", "укрупнённый"):
        missed = score.reports[name].missed
        found += [(name, position) for position in missed if id(position) not in before]
        before |= {id(position) for position in missed}
    return found


def write_lost(path: Path, scores: list[TenderScore]) -> None:
    """Потерянные пары с книгой поимённо: каждую надо объяснить."""
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream, delimiter=";")
        writer.writerow(["тендер", "в каком перечне пропала", "строка книги", "кол-во", "ед."])
        for score in scores:
            for name, position in lost_pairs(score):
                writer.writerow(
                    [score.name, name, _full(position), position.quantity, position.unit or ""]
                )


def _step_lines(title: str, step: Step, unpaired: int) -> list[str]:
    lines = [
        title,
        f"  таких строк в разборе: {step.total}, из них попали в вопросы: {step.asked}",
        f"  модель узнала: {step.recognised}, код не дал убрать: {step.blocked}",
        f"  УБРАНО ВЕРНО: {step.removed}",
        f"  ПОТЕРЯНО НУЖНЫХ (есть в книге): {step.lost}",
        f"  строк книги перестало сходиться с перечнем: {unpaired}",
        f"  убрано верных строк, которых нет в книге: {step.lost_valid}",
        f"  убрано другого лишнего: {step.other}",
    ]
    if step.products:
        lines.append(f"  остались строкой как само изделие: {step.products}")
    return lines


def summary(probe: Probe, answers: Answers) -> tuple[str, list[TenderScore]]:
    """Итог без названий позиций, его можно прислать в чат."""
    tenders = {tender.name: tender for tender in probe.tenders}
    scores = [score_tender(tenders[found.name], found) for found in answers.tenders]
    lines = [
        f"Модель: {answers.model}, паспорт объекта: {'да' if answers.with_passport else 'нет'}",
        "",
        "тендер | вопросов | без ответа | минут",
    ]
    for found in answers.tenders:
        lines.append(
            f"{found.name} | {found.asked} | {len(found.failed)} | {found.seconds / 60:.1f}"
        )
    total = sum(found.seconds for found in answers.tenders)
    lines += [f"всего минут: {total / 60:.1f}", ""]
    lost = Counter(name for score in scores for name, _ in lost_pairs(score))
    lines += _step_lines(
        "ПОВТОРЫ ИЗ ДРУГОГО ДОКУМЕНТА",
        sum((s.twins for s in scores), Step()),
        lost["без повторов"],
    )
    parts = sum((s.parts for s in scores), Step())
    lines += ["", *_step_lines("СОСТАВ ИЗДЕЛИЯ", parts, lost["укрупнённый"]), ""]
    lines += ["СВЕРКА С КНИГОЙ", "тендер | перечень | строк | пар | полнота | точность | лишних"]
    for score in scores:
        for name, report in score.reports.items():
            lines.append(
                f"{score.name} | {name} | {report.pred_count} | {report.matched} | "
                f"{report.recall:.1%} | {report.precision:.1%} | {report.extra}"
            )
    return "\n".join(lines), scores


def _full(position: Position) -> str:
    return f"{position.name} {position.mark or ''}".strip()


def write_details(
    path: Path, probe: Probe, answers: Answers, scores: list[TenderScore]
) -> None:
    """Все ответы построчно, чтобы посмотреть глазами."""
    tenders = {tender.name: tender for tender in probe.tenders}
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream, delimiter=";")
        writer.writerow(
            [
                "тендер", "вопрос", "строка", "кол-во", "с чем сравнивали или изделие", "кол-во",
                "ответ модели", "пояснение модели", "код не дал", "строка на самом деле",
                "убрана",
            ]
        )  # fmt: skip
        for found, score in zip(answers.tenders, scores):
            rows = tenders[found.name].rows
            for twin in found.twins:
                left, right = rows[twin.row], rows[twin.other]
                gone = [i for i in (twin.row, twin.other) if i in score.replaced]
                truth = "одно и то же" if left.item == right.item else "разное"
                writer.writerow(
                    [
                        found.name, "повтор", _full(left.position), left.position.quantity,
                        _full(right.position), right.position.quantity, _SAID[twin.answer],
                        twin.why, twin.blocked or "", truth,
                        "да" if gone and twin.answer == "same" and not twin.blocked else "",
                    ]
                )  # fmt: skip
            for part in found.parts:
                row = rows[part.row]
                product = part.product_heading or ""
                if part.product_row is not None:
                    product = _full(rows[part.product_row].position)
                writer.writerow(
                    [
                        found.name, "состав", _full(row.position), row.position.quantity, product,
                        "", "часть" if part.is_part else "отдельно", "", part.blocked or "",
                        _TRUTH[row.truth], "да" if part.row in score.hidden else "",
                    ]
                )  # fmt: skip

"""Файл пробы: строки перечней, верные ответы и вопросы к модели."""

from __future__ import annotations

from enum import Enum
from pathlib import Path

from pydantic import BaseModel, Field

from tender.schema import Position


class Truth(str, Enum):
    """Что известно о строке из сверки с книгой и ручного разбора лишних строк."""

    MATCHED = "matched"
    TWIN = "twin"
    PART = "part"
    SAME_VOLUME = "same_volume"
    OTHER_NAME = "other_name"
    NOT_IN_BOOK = "not_in_book"
    NOT_SUPPLY = "not_supply"
    UNCLEAR = "unclear"


class Row(BaseModel):
    """Строка перечня с местом в документах и верным ответом."""

    position: Position
    place: str = ""
    text: str = ""
    heading: str = ""
    truth: Truth = Truth.MATCHED
    #: Строки с одинаковым номером — одно и то же изделие.
    item: int = -1


class TwinQuestion(BaseModel):
    """Строка и похожие на неё строки из других документов."""

    row: int
    others: list[int]


class PartQuestion(BaseModel):
    """Соседние строки одной таблицы и заголовки, которые над ними стоят."""

    rows: list[int]
    headings: list[str] = Field(default_factory=list)


class ProbeTender(BaseModel):
    """Один тендер в пробе."""

    name: str
    about: str
    rows: list[Row]
    book: list[Position]
    twins: list[TwinQuestion] = Field(default_factory=list)
    parts: list[PartQuestion] = Field(default_factory=list)


class Probe(BaseModel):
    """Весь файл пробы."""

    tenders: list[ProbeTender]


class Passport(BaseModel):
    """Короткий паспорт объекта, который составила модель."""

    object: str
    work: str
    systems: list[str]
    existing: list[str]

    def text(self) -> str:
        """Паспорт для следующих вопросов."""
        return "\n".join(
            (
                f"Объект: {self.object}",
                f"Что делают: {self.work}",
                f"Системы: {'; '.join(self.systems)}",
                f"Уже есть на объекте: {'; '.join(self.existing) or 'не указано'}",
            )
        )


class TwinAnswer(BaseModel):
    """Ответ о паре строк. ``blocked`` — почему код не дал склеить."""

    row: int
    other: int
    answer: str
    why: str = ""
    blocked: str | None = None


class PartAnswer(BaseModel):
    """Ответ о строке таблицы: номер строки-изделия или заголовок, либо ничего."""

    row: int
    product_row: int | None = None
    product_heading: str | None = None
    blocked: str | None = None

    @property
    def is_part(self) -> bool:
        """Модель назвала изделие, частью которого считает строку."""
        return self.product_row is not None or self.product_heading is not None


class TenderAnswers(BaseModel):
    """Ответы модели по одному тендеру."""

    name: str
    passport: Passport | None = None
    twins: list[TwinAnswer] = Field(default_factory=list)
    parts: list[PartAnswer] = Field(default_factory=list)
    asked: int = 0
    failed: list[str] = Field(default_factory=list)
    seconds: float = 0


class Answers(BaseModel):
    """Все ответы одного прогона."""

    model: str
    with_passport: bool
    tenders: list[TenderAnswers]


def save(path: Path, value: BaseModel) -> None:
    """Записать файл пробы или ответы."""
    path.write_text(value.model_dump_json(indent=1) + "\n", encoding="utf-8")


def load_probe(path: Path) -> Probe:
    """Прочитать файл пробы."""
    return Probe.model_validate_json(path.read_text(encoding="utf-8"))

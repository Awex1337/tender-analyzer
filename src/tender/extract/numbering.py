"""Пропуски в нумерации позиций: есть 4 и 6, а 5 нет."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

__all__ = ["Gap", "Numbering", "label_of"]

#: Номер позиции: «7», «7.», «5.4.1».
_LABEL_RE = re.compile(r"\d{1,3}(?:\.\d{1,3}){0,3}\.?")

#: Разрыв больше этого — другая нумерация или ошибка чтения, а не пропажа строк.
_MAX_GAP = 40

Label = tuple[int, ...]


@dataclass(frozen=True, slots=True)
class Gap:
    """Пропущенные номера между двумя прочитанными строками.

    Attributes:
        missing: Пропущенные номера по порядку.
        after: Номер перед пропуском; пустой, если пропали первые номера раздела.
        before: Номер после пропуска.
        place: Место строки с номером ``before``, как его передали в :meth:`Numbering.row`.
    """

    missing: tuple[str, ...]
    after: str
    before: str
    place: object


def label_of(text: str) -> Label | None:
    """Номер позиции из ячейки или ``None``, если там что-то другое."""
    value = text.strip()
    if not _LABEL_RE.fullmatch(value):
        return None
    label = tuple(int(part) for part in value.rstrip(".").split("."))
    return label if all(label) else None


def _text(label: Label) -> str:
    return ".".join(str(part) for part in label)


@dataclass(slots=True)
class Numbering:
    """Следит за номерами строк одной таблицы, в том числе на нескольких листах.

    Строка без номера занимает номер: заголовок раздела часто считают при нумерации,
    хотя сам номер не печатают. Поэтому пропуск не больше числа таких строк — не пропуск.
    """

    gaps: list[Gap] = field(default_factory=list)
    _last: dict[Label, int] = field(default_factory=dict)
    _blank: int = 0

    def restart(self) -> None:
        """Началась другая таблица: её номера с прежними не связаны."""
        self._last.clear()
        self._blank = 0

    def row(self, text: str, place: object = None) -> None:
        """Учесть следующую строку таблицы.

        Args:
            text: Ячейка с номером; пустая у строк без номера.
            place: Место строки, попадёт в :class:`Gap`.
        """
        if not text.strip():
            self._blank += 1
            return
        label = label_of(text)
        if label is None:
            return
        for depth in range(1, len(label) + 1):
            self._visit(label[:depth], place)
        self._blank = 0

    def _visit(self, label: Label, place: object) -> None:
        section, number = label[:-1], label[-1]
        last = self._last.get(section, 0)
        if last == number:
            return
        # Первый номер новой таблицы ничего не говорит о строках до него.
        known = bool(self._last)
        missing = number - last - 1
        if known and self._blank < missing <= _MAX_GAP:
            self.gaps.append(
                Gap(
                    missing=tuple(_text((*section, n)) for n in range(last + 1, number)),
                    after=_text((*section, last)) if last else "",
                    before=_text(label),
                    place=place,
                )
            )
        self._last[section] = number
        for other in [key for key in self._last if len(key) > len(section) and key[: len(section)] == section]:
            del self._last[other]

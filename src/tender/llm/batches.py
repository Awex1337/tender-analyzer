"""Деление пакета по целым исходным элементам с сохранением порядка."""

from collections import deque
from dataclasses import dataclass


@dataclass
class LimitState:
    # В контроле храним только этот признак, без traceback с текстом документа.
    split: bool = False

    def retry(self, pending: deque, batch: list, overlap: int = 0) -> bool:
        """Вернуть обе части в очередь. Каждая строго меньше исходной."""
        if len(batch) <= overlap + 1:
            return False
        end = (len(batch) + overlap) // 2
        pending.appendleft(batch[end - overlap:])
        pending.appendleft(batch[:end])
        self.split = True
        return True

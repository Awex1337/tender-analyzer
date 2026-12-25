"""Поиск дублей документов и книг расчёта в описи пакета тендера.

Модуль работает только на данных описи: файлы на диске читаются лишь для
поиска листа «Мат» (:func:`tender.ingest.textinfo.is_answer_book`). LLM не
используется, глобального состояния нет.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Set
from pathlib import Path, PurePosixPath
from types import MappingProxyType

from rapidfuzz.fuzz import ratio, token_set_ratio

from tender.ingest.inventory import DocType, DocumentRecord
from tender.ingest.textinfo import is_answer_book
from tender.ingest.unpack import ARCHIVE_EXTS
from tender.sites import differ

__all__ = [
    "USE_FULL",
    "USE_JOBS",
    "USE_SECTION",
    "dup_stem",
    "format_rank",
    "mark_answer_books",
    "mark_duplicates",
    "norm_name",
]

# Расширения книг расчёта: лист «Мат» ищется только в них.
_BOOK_EXTS = frozenset({".xlsx", ".xlsm"})

# Схожесть нормализованных имён, при которой документы считаются одним документом.
_NAME_RATIO_MIN = 85.0
_NAME_TOKEN_SET_MIN = 90.0

# Минимальная длина нормализованного имени: короткие имена («1.pdf») не сравниваются.
_MIN_STEM_LEN = 4

# Ведущие номера, точки и пробелы имени: «15ВОР изм 2» -> «вор изм 2».
_LEADING_JUNK_RE = r"^[\d\s.]+"

# Символы, заменяемые на обычный пробел при нормализации.
_SPACE_LIKE = ("_", "\u00a0")

# Числа, слова и ведущий номер имени: по ним различаются похожие документы.
_NUMBER_RE = re.compile(r"\d+")
_WORD_RE = re.compile(r"[a-zа-я]+")
_LEADING_NUMBER_RE = re.compile(r"[\d\s.]*")

# Насколько полно программа разберёт документ: чем больше, тем лучше; 0 — не разберёт.
_Useful = Callable[[DocumentRecord], int]
USE_JOBS = 1
USE_SECTION = 2
USE_FULL = 3


def norm_name(s: str) -> str:
    """Нормализовать имя документа для сравнения.

    Строчные буквы, «ё» -> «е», подчёркивания и неразрывные пробелы -> обычные
    пробелы, схлопывание повторов пробелов и ``strip()``. Дефисы, точки и цифры
    сохраняются.

    Args:
        s: Имя файла или любое другое сравнимое имя.

    Returns:
        Нормализованное имя.
    """
    lowered = s.lower().replace("ё", "е")
    for char in _SPACE_LIKE:
        lowered = lowered.replace(char, " ")
    return " ".join(lowered.split())


def format_rank(rec: DocumentRecord) -> int:
    """Чем меньше значение, тем предпочтительнее формат записи.

    ``.xlsx``/``.xlsm`` — 0, ``.docx`` — 1, ``.pdf`` с текстовым слоем — 2,
    прочий ``.pdf`` — 3, всё остальное — 4.

    Args:
        rec: Запись описи.

    Returns:
        Ранг формата.
    """
    ext = rec.ext.lower()
    if ext in _BOOK_EXTS:
        return 0
    if ext == ".docx":
        return 1
    if ext == ".pdf":
        return 2 if rec.has_text_layer is True else 3
    return 4


def dup_stem(path: str) -> str:
    """Сравнимое имя документа: ``path`` без расширения, нормализованное и без номера.

    Args:
        path: Путь записи описи (разделитель любой, ``PurePosixPath``).

    Returns:
        Нормализованное имя без ведущего номера.
    """
    stem = PurePosixPath(path).stem
    return norm_name(stem).lstrip("0123456789 .")


def _names_similar(left: str, right: str) -> bool:
    """True, когда два нормализованных имени похожи по любому из порогов."""
    if ratio(left, right) >= _NAME_RATIO_MIN:
        return True
    return token_set_ratio(left, right) >= _NAME_TOKEN_SET_MIN


def _numbers(text: str) -> list[int]:
    """Числа текста по возрастанию; «02» и «2» — одно число."""
    return sorted(int(number) for number in _NUMBER_RE.findall(text))


def _leading_numbers(path: str) -> list[int]:
    """Числа ведущего номера имени: «1.2 План» -> [1, 2]."""
    match = _LEADING_NUMBER_RE.match(norm_name(PurePosixPath(path).stem))
    return _numbers(match.group()) if match else []


def _both_differ(left: list[int], right: list[int]) -> bool:
    """True, когда числа есть с обеих сторон и они разные."""
    return bool(left and right and left != right)


def _different_documents(first: str, second: str) -> bool:
    """True, когда пути с похожими именами ведут к разным документам.

    Разные номера в именах («Чертеж 1» и «Чертеж 2»), разные ведущие номера,
    разные номера папок («Том 1» и «Том 2») или по своему слову в каждом имени
    («ТТ» и «ТН»). Номер только с одной стороны у ведущих номеров и папок
    различием не считается.

    Args:
        first: Путь первой записи описи.
        second: Путь второй записи описи.

    Returns:
        True для разных документов.
    """
    left, right = dup_stem(first), dup_stem(second)
    if _numbers(left) != _numbers(right):
        return True
    if _both_differ(_leading_numbers(first), _leading_numbers(second)):
        return True
    folders = [_numbers(str(PurePosixPath(path).parent)) for path in (first, second)]
    if _both_differ(*folders):
        return True
    left_words, right_words = set(_WORD_RE.findall(left)), set(_WORD_RE.findall(right))
    return bool(left_words - right_words and right_words - left_words)


def _sort_key(
    record: DocumentRecord, useful: _Useful, chosen: Set[str]
) -> tuple[int, bool, int, int, str]:
    """Ключ предпочтительности: разбирается ли, выбран ли человеком, формат, длина пути, путь."""
    return (
        -useful(record),
        record.path not in chosen,
        format_rank(record),
        len(record.path),
        record.path,
    )


def _mark_same_hash(
    records: list[DocumentRecord], useful: _Useful, chosen: Set[str], sites: Mapping[str, str]
) -> None:
    """Пометить записи с одинаковым хешем: выживает разбираемая, выбранная, первая по пути.

    Одинаковая спецификация в папках двух объектов нужна дважды, поэтому выживает по
    записи на каждый объект.
    """
    by_hash: dict[str, list[DocumentRecord]] = {}
    for record in records:
        by_hash.setdefault(record.sha256, []).append(record)

    for group in by_hash.values():
        if len(group) < 2:
            continue
        group.sort(
            key=lambda record: (
                -useful(record),
                record.path not in chosen,
                record.path not in sites,
                record.path,
            )
        )
        keepers: list[DocumentRecord] = []
        for record in group:
            site = sites.get(record.path)
            keeper = next((other for other in keepers if not differ(site, sites.get(other.path))), None)
            if keeper is None:
                keepers.append(record)
                continue
            record.duplicate_of = keeper.path
            record.duplicate_reason = "same_hash"
            record.relevant = False


def _candidates(records: list[DocumentRecord]) -> list[DocumentRecord]:
    """Записи, участвующие во втором проходе, отсортированные по пути."""
    found = [
        record
        for record in records
        if record.duplicate_of is None
        and record.converted_to is None
        and record.ext.lower() not in ARCHIVE_EXTS
        and record.doc_type != DocType.ANSWER_BOOK
        and len(dup_stem(record.path)) >= _MIN_STEM_LEN
    ]
    return sorted(found, key=lambda record: record.path)


def _mark_same_doc_other_format(
    records: list[DocumentRecord], useful: _Useful, chosen: Set[str], sites: Mapping[str, str]
) -> None:
    """Пометить один документ в двух форматах: выживает разбираемый, выбранный, лучший формат."""
    pending = _candidates(records)

    for idx, first in enumerate(pending):
        if first.duplicate_of is not None:
            continue
        first_stem = dup_stem(first.path)

        for second in pending[idx + 1 :]:
            if first.duplicate_of is not None:
                break
            if second.duplicate_of is not None or first.ext.lower() == second.ext.lower():
                continue
            if not _names_similar(first_stem, dup_stem(second.path)):
                continue
            if _different_documents(first.path, second.path) or differ(
                sites.get(first.path), sites.get(second.path)
            ):
                continue

            keeper, loser = sorted((first, second), key=lambda record: _sort_key(record, useful, chosen))
            if useful(keeper) == USE_SECTION and (loser.ext.lower() != ".pdf" or loser.scan_pages):
                # В Word может не быть того, что лежит в сканах PDF или в книге Excel.
                continue
            if any(a.section and b.doc_type is DocType.VOR for a, b in ((first, second), (second, first))):
                # Ведомость объёмов работ рядом с разделом проекта — другой документ.
                continue
            loser.duplicate_of = keeper.path
            loser.duplicate_reason = "same_doc_other_format"
            loser.relevant = False
            if loser is first:
                break


def mark_duplicates(
    records: list[DocumentRecord],
    useful: _Useful | None = None,
    chosen: Set[str] = frozenset(),
    sites: Mapping[str, str] = MappingProxyType({}),
) -> None:
    """Пометить дубли в ``records`` на месте: сначала по хешу, затем по формату.

    В обоих проходах сначала выигрывает запись, которую программа разберёт
    (``useful``): иначе из двух копий осталась бы та, что в перечень не попадёт.

    В первом проходе выигрывает запись с минимальным ``path`` среди записей с
    одинаковым ``sha256``. Во втором проходе сравниваются только исходники
    (без ``converted_to``), не архивы и не книги расчёта, с нормализованным
    именем длиной не менее :data:`_MIN_STEM_LEN` символов и разными расширениями;
    выигрывает запись с меньшим :func:`format_rank`, при равенстве — с более
    коротким ``path``. Похожие имена с разными номерами — разные документы.

    Args:
        records: Записи описи; меняются на месте.
        useful: Разберёт ли программа документ; ``None`` — считать все равными.
            Типы записей к этому времени должны быть определены.
        chosen: Пути файлов, которые человек сам велел читать: они важнее своих
            копий, если программа разберёт и те и другие.
        sites: Объекты, названные в путях файлов: документы разных объектов не копии.
    """
    check: _Useful = useful if useful is not None else (lambda _record: True)
    _mark_same_hash(records, check, chosen, sites)
    _mark_same_doc_other_format(records, check, chosen, sites)


def mark_answer_books(records: list[DocumentRecord], files_dir: Path) -> bool:
    """Пометить книги расчёта (листы «Мат») и вернуть, найдена ли хотя бы одна.

    Ошибки чтения книги не прерывают обход: в ``rec.warnings`` добавляется
    сообщение, а обход продолжается.

    Args:
        records: Записи описи; меняются на месте.
        files_dir: Корень рабочей папки, от которого отсчитывается ``rec.path``.

    Returns:
        True, если найдена хотя бы одна книга расчёта.
    """
    root = Path(files_dir)
    found_any = False

    for record in records:
        if record.ext.lower() not in _BOOK_EXTS:
            continue
        try:
            is_book = is_answer_book(root / record.path)
        except Exception as error:  # noqa: BLE001 - обход описи не должен падать.
            record.warnings.append(f"не удалось прочитать книгу: {error}")
            continue

        if not is_book:
            continue

        record.doc_type = DocType.ANSWER_BOOK
        record.doc_type_reason = "книга с листом Мат"
        record.relevant = False
        record.warnings.append("в raw лежит книга расчёта — ей место рядом с raw")
        found_any = True

    return found_any

"""Поиск дублей документов и книг расчёта в описи пакета тендера.

Модуль работает только на данных описи: файлы на диске читаются лишь для
поиска листа «Мат» (:func:`tender.ingest.textinfo.is_answer_book`). LLM не
используется, глобального состояния нет.
"""

from __future__ import annotations

from pathlib import Path, PurePosixPath

from rapidfuzz.fuzz import ratio, token_set_ratio

from tender.ingest.inventory import DocType, DocumentRecord
from tender.ingest.textinfo import is_answer_book
from tender.ingest.unpack import ARCHIVE_EXTS

__all__ = [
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


def _better(left: DocumentRecord, right: DocumentRecord) -> bool:
    """True, когда ``left`` — лучший представитель пары: формат, затем путь."""
    ranks = (format_rank(left), format_rank(right))
    if ranks[0] != ranks[1]:
        return ranks[0] < ranks[1]
    if left.path != right.path:
        return left.path < right.path
    return False


def _mark_same_hash(records: list[DocumentRecord]) -> None:
    """Пометить записи с одинаковым хешем: выживает первая по пути."""
    by_hash: dict[str, list[DocumentRecord]] = {}
    for record in records:
        by_hash.setdefault(record.sha256, []).append(record)

    for group in by_hash.values():
        if len(group) < 2:
            continue
        group.sort(key=lambda record: record.path)
        keeper = group[0]
        for record in group[1:]:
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


def _mark_same_doc_other_format(records: list[DocumentRecord]) -> None:
    """Пометить один документ в двух форматах: выживает запись лучшего формата."""
    pending = _candidates(records)

    for idx, first in enumerate(pending):
        if first.duplicate_of is not None:
            continue
        first_stem = dup_stem(first.path)

        for second in pending[idx + 1 :]:
            if second.duplicate_of is not None or first.ext.lower() == second.ext.lower():
                continue
            if not _names_similar(first_stem, dup_stem(second.path)):
                continue

            keeper, loser = (
                (first, second) if _better(first, second) else (second, first)
            )
            loser.duplicate_of = keeper.path
            loser.duplicate_reason = "same_doc_other_format"
            loser.relevant = False


def mark_duplicates(records: list[DocumentRecord]) -> None:
    """Пометить дубли в ``records`` на месте: сначала по хешу, затем по формату.

    В первом проходе выигрывает запись с минимальным ``path`` среди записей с
    одинаковым ``sha256``. Во втором проходе сравниваются только исходники
    (без ``converted_to``), не архивы и не книги расчёта, с нормализованным
    именем длиной не менее :data:`_MIN_STEM_LEN` символов и разными расширениями;
    выигрывает запись с меньшим :func:`format_rank`, при равенстве — с более
    коротким ``path``.

    Args:
        records: Записи описи; меняются на месте.
    """
    _mark_same_hash(records)
    _mark_same_doc_other_format(records)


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

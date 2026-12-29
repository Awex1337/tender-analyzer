"""Проверка состава пакета: что будет прочитано, что нет и чего не хватает.

Работает по готовой описи и ничего не читает заново. Экран «Документы»
показывает результат до обработки.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from tender.extract.run import is_supported
from tender.ingest.formats import unreadable_text
from tender.ingest.inventory import DocType, DocumentRecord, Inventory
from tender.ingest.overrides import source_hashes
from tender.ingest.sections import OTHER_KEY, SECTIONS, Search, section_label
from tender.ingest.unpack import ARCHIVE_EXTS, UNPACKED_SUFFIX
from tender.problems import record_reasons

__all__ = [
    "Composition",
    "FileCheck",
    "check_composition",
    "scan_text",
]

# Больше стольких промежутков страниц в замечании не перечисляется.
_MAX_RANGES = 3

UNKNOWN_NOTE = "Укажите, что это"

# Почему человеку стоит открыть файл: оборудования из него программа не взяла.
_DOUBT_UNKNOWN = "Программа не поняла, что это"
_DOUBT_OTHER = "Иная документация, в разбор не берётся"
_DOUBT_EMPTY = "Таблиц с оборудованием и материалами не найдено"
_DOUBT_FORMAT = "Раздел в этом формате программа сама не проверяет"
_DOUBT_CODE = "Раздел узнан только по шифру, он может значить и другое"
_DOUBT_TABLE = "Есть таблица с количеством, оборудование из неё не взято"
_DOUBT_PAGES = "Есть страницы без текста, они не прочитаны"
_DOUBT_SCAN = "Текст не читается, таблицы с оборудованием могли остаться незамеченными"

# С какой доли страниц без текста документ считается нечитаемым.
_SCAN_SHARE = 0.5

# Что ищется в файле.
_SEARCH_ALL = "Ищем оборудование, материалы, работы"
_SEARCH_JOBS = "Ищем только работы и машины"
_SEARCH_NONE = "Не разбирается"

# Документы, в которых бывают только работы и машины.
_JOB_TYPES = (DocType.PROJECT_SECTION, DocType.PNR_PROGRAM, DocType.ESTIMATE)


@dataclass(frozen=True, slots=True)
class FileCheck:
    """Один файл пакета глазами пользователя.

    Attributes:
        path: Путь в описи.
        title: Путь для показа: папка распакованного архива названа его именем.
        doc_type: Тип документа.
        relevant: Учитывается ли файл.
        usable: Можно ли его учитывать: формат читается, преобразование удалось.
        will_read: Будет ли файл прочитан при обработке.
        reason: Почему файл не читается; пусто — причин нет.
        note: Замечание для пользователя; пусто — замечаний нет.
        section: Раздел проектной документации; пусто — файл не раздел.
        search: Что программа ищет в файле; пусто — говорить об этом незачем.
        doubt: Почему файл стоит проверить человеку; пусто — не стоит или уже проверен.
        copy: Это копия другого файла тендера.
    """

    path: str
    title: str
    doc_type: DocType
    relevant: bool
    usable: bool
    will_read: bool
    reason: str = ""
    note: str = ""
    section: str = ""
    search: str = ""
    doubt: str = ""
    copy: bool = False
    source_sha256: str = ""

    @property
    def label(self) -> str:
        """Название раздела или пустая строка."""
        return section_label(self.section)


@dataclass(frozen=True, slots=True)
class Composition:
    """Состав пакета.

    Attributes:
        files: Файлы пакета в порядке описи.
        has_tech_part: Есть ли читаемая техническая часть.
    """

    files: list[FileCheck] = field(default_factory=list)
    has_tech_part: bool = False

    @property
    def unknown(self) -> list[FileCheck]:
        """Файлы, назначение которых программа не поняла."""
        return [item for item in self.files if item.note == UNKNOWN_NOTE]

    @property
    def doubtful(self) -> list[FileCheck]:
        """Файлы, из которых оборудование не взято, а человек их ещё не проверил."""
        return [item for item in self.files if item.doubt]

    @property
    def unread(self) -> list[FileCheck]:
        """Файлы, которые программа прочитать не может, с причиной."""
        return [item for item in self.files if item.reason]


def _pages_text(pages: list[int]) -> str:
    """Страницы промежутками: ``[4, 5, 6, 9]`` — «4–6, 9»."""
    ranges: list[list[int]] = []
    for page in sorted(set(pages)):
        if ranges and page == ranges[-1][1] + 1:
            ranges[-1][1] = page
        else:
            ranges.append([page, page])
    if len(ranges) > _MAX_RANGES:
        return ""
    return ", ".join(f"{a}" if a == b else f"{a}–{b}" for a, b in ranges)


def scan_text(record: DocumentRecord) -> str:
    """Замечание о скане: весь документ или отдельные страницы."""
    if record.has_text_layer is False:
        return "Скан"
    if not record.scan_pages:
        return ""
    listed = _pages_text(record.scan_pages)
    if not listed:
        return f"Сканов страниц: {len(set(record.scan_pages))}"
    word = "Страница" if listed.isdigit() else "Страницы"
    return f"{word} {listed}: скан"


def _title(path: str) -> str:
    """Путь для показа: «Том__unpacked/а.pdf» превращается в «Том/а.pdf»."""
    return "/".join(part.removesuffix(UNPACKED_SUFFIX) for part in path.split("/"))


def _capital(text: str) -> str:
    return text[:1].upper() + text[1:]


def _note(record: DocumentRecord) -> str:
    """Замечание о файле, который читается."""
    if record.duplicate_of is not None:
        name = _title(record.duplicate_of)
        if record.duplicate_reason == "same_hash":
            return f"Копия файла «{name}»"
        return f"То же, что «{name}»"
    if record.ext.lower() in ARCHIVE_EXTS:
        return "Распакован, файлы показаны отдельно"
    if record.doc_type is DocType.UNKNOWN:
        return UNKNOWN_NOTE
    if record.spec_pages:
        listed = _pages_text(record.spec_pages)
        return f"Читаются только страницы {listed}" if listed else (
            f"Читаются только страницы со спецификацией: {len(record.spec_pages)}"
        )
    return scan_text(record)


def _search(record: DocumentRecord, will_read: bool) -> str:
    """Что программа ищет в файле."""
    if will_read:
        jobs = record.jobs_only or record.doc_type in _JOB_TYPES
        return _SEARCH_JOBS if jobs else _SEARCH_ALL
    return _SEARCH_NONE


def _doubt(record: DocumentRecord) -> str:
    """Почему файл стоит открыть человеку: программа не взяла из него оборудование."""
    if record.checked or (record.relevant and not record.jobs_only):
        return ""
    if record.doc_type is DocType.UNKNOWN:
        return _DOUBT_UNKNOWN
    section = SECTIONS.get(record.section or "")
    if section is None and not record.jobs_only:
        return _DOUBT_EMPTY if record.doc_type is DocType.PROJECT_SECTION else ""
    if section is not None and section.key == OTHER_KEY:
        return _DOUBT_OTHER
    if record.scan_pages:
        many = len(record.scan_pages) > (record.pages or 0) * _SCAN_SHARE
        return _DOUBT_SCAN if many else _DOUBT_PAGES
    if record.section_unclear:
        return _DOUBT_CODE
    if section is not None and record.ext.lower() != ".pdf" and record.doc_type is not DocType.ESTIMATE:
        return _DOUBT_FORMAT
    if record.doc_type is not DocType.PROJECT_SECTION:
        return ""
    if section.search is Search.NONE and record.other_table_pages:
        listed = _pages_text(record.other_table_pages)
        return f"{_DOUBT_TABLE}: стр. {listed}" if listed else _DOUBT_TABLE
    return _DOUBT_EMPTY if section.search is Search.SUPPLY else ""


def check_composition(inv: Inventory) -> Composition:
    """Состав пакета по описи; сама опись не изменяется.

    Исходник, который успешно преобразован в новый формат, отдельно не
    показывается: его место занимает преобразованный файл.
    """
    files: list[FileCheck] = []
    has_tech_part = False
    hashes = source_hashes(inv.documents)
    for record in inv.documents:
        if record.converted_to is not None:
            continue
        reason = _capital("; ".join(record_reasons(record, inv.documents)))
        archive = record.ext.lower() in ARCHIVE_EXTS
        usable = (
            not archive and record.status == "ok" and unreadable_text(record.path) is None
        )
        will_read = usable and record.relevant and is_supported(record.doc_type, record.ext)
        own = usable and not reason and record.duplicate_of is None
        files.append(
            FileCheck(
                path=record.path,
                source_sha256=hashes[record.path],
                title=_title(record.path),
                doc_type=record.doc_type,
                relevant=record.relevant,
                usable=usable,
                will_read=will_read,
                reason=reason,
                note=reason or _note(record),
                section=record.section or "",
                search=_search(record, will_read) if own else "",
                doubt=_doubt(record) if own else "",
                copy=record.duplicate_of is not None,
            )
        )
        if record.doc_type is DocType.TECH_PART and usable and not reason:
            has_tech_part = True
    return Composition(files=files, has_tech_part=has_tech_part)

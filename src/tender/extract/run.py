"""Прогон разбора всего пакета тендера по описи документов.

Модуль читает ``inventory.json`` рабочего каталога тендера, разбирает каждый
релевантный документ (ВОР в Excel, таблицы и текст DOCX, спецификации и опросные
листы в PDF), дорабатывает «трудные» ячейки через LLM, объединяет дубликаты внутри
одного документа и сохраняет результаты: ``positions.json``, ``works.json``,
``machines.json``, ``dismantled.json``, ``positions.xlsx``, ``unparsed.md`` и
``extract_report.md``.
"""

from __future__ import annotations

import json
import time
from tempfile import TemporaryDirectory
from uuid import uuid4

from tender.safe_store import EXTRACT, PENDING, check_ready, publish
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

from pydantic import BaseModel, Field

from tender.config import work_dir
from tender.export.mat_xlsx import export_mat_xlsx
from tender.extract import estimate, pdf_spec, questionnaire, tz_text
from tender.extract.base import (
    ExtractResult,
    HardCell,
    LeftRow,
    Leftovers,
    MachineItem,
    WorkItem,
    snippet,
)
from tender.extract.docx_tables import extract as extract_docx
from tender.extract.llm_cells import extract_hard_cells, write_unparsed
from tender.extract.vor_xlsx import extract as extract_vor
from tender.leftovers import LEFTOVERS_NAME
from tender.ingest.formats import unreadable_text
from tender.ingest.sections import ESTIMATE_KEY
from tender.ingest.inventory import DocType, Inventory, copies_match, load_inventory
from tender.ingest.textinfo import extract_head
from tender.normalize import norm_text
from tender.schema import Position, PositionList, SourceRef, save_positions
from tender.sites import assign_sites
from tender.storage_lock import inventory_lock

if TYPE_CHECKING:  # pragma: no cover - только для подсказок типов
    from tender.llm.client import LLMClient

__all__ = ["ExtractSummary", "NoInventoryError", "is_supported", "run_extract"]

# Имена файлов результатов в рабочем каталоге тендера.
INVENTORY_NAME = "inventory.json"
POSITIONS_NAME = "positions.json"
WORKS_NAME = "works.json"
MACHINES_NAME = "machines.json"
POSITIONS_XLSX_NAME = "positions.xlsx"
UNPARSED_NAME = "unparsed.md"
DISMANTLED_NAME = "dismantled.json"
REPORT_NAME = "extract_report.md"

# Расширения, разбираемые для каждого типа документа.
_VOR_EXTS = frozenset({".xlsx", ".xlsm"})
_DOCX_EXTS = frozenset({".docx"})
_PDF_EXTS = frozenset({".pdf"})
_ESTIMATE_EXTS = _VOR_EXTS | _DOCX_EXTS | _PDF_EXTS

# Строка отчёта о документе, тип которого не разбирается.
_UNSUPPORTED = "тип документа не поддерживается"

# Строка с материалами одной ячейкой, которую не разобрали ни правила, ни модель.
_HARD_CELL = "материалы записаны одной ячейкой, разделить их не удалось"


class NoInventoryError(Exception):
    """В рабочем каталоге тендера нет описи документов."""


class ExtractSummary(BaseModel):
    """Итог прогона разбора пакета тендера.

    Attributes:
        per_doc: Число позиций, найденных в каждом документе.
        report: Строки человекочитаемого отчёта.
        warnings: Предупреждения всех документов и разбора ячеек.
        positions: Число позиций в итоговом перечне.
        works: Число работ ведомости объёмов работ.
        machines: Число строк таблиц машин и механизмов.
        hard_cells: Число «трудных» ячеек, пришедших из документов.
        unparsed: Число ячеек, которые не разобрал ни правилами разбора, ни LLM.
        llm_calls: Число запросов к модели.
        duration_s: Длительность прогона в секундах.
        saved: Пути записанных файлов результатов.
        dismantled: Число позиций демонтажа.
        ocr_pages: Число страниц, прочитанных через OCR.
        dropped: Число строк и ответов, отброшенных проверкой.
        left: Число строк таблиц с количеством, которые не удалось разобрать.
    """

    per_doc: dict[str, int] = Field(default_factory=dict)
    report: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    positions: int = 0
    works: int = 0
    machines: int = 0
    hard_cells: int = 0
    unparsed: int = 0
    llm_calls: int = 0
    duration_s: float = 0.0
    saved: list[str] = Field(default_factory=list)
    dismantled: int = 0
    ocr_pages: int = 0
    dropped: int = 0
    left: int = 0


def _suffix(doc_path: str) -> str:
    """Расширение пути документа в нижнем регистре, всегда с точкой."""
    suffix = Path(doc_path).suffix.lower()
    return suffix if suffix.startswith(".") else f".{suffix}" if suffix else ""


def _with_path(path: str, warning: str) -> str:
    """Предупреждение с путём документа в начале; повторно путь не добавляется."""
    prefix = f"{path}: "
    return warning if warning.startswith(prefix) else prefix + warning


def _merge_results(first: ExtractResult, second: ExtractResult) -> ExtractResult:
    """Сложить результаты двух экстракторов одного документа."""
    stats = dict(first.stats)
    for key, value in second.stats.items():
        stats[key] = stats.get(key, 0) + value
    return ExtractResult(
        positions=[*first.positions, *second.positions],
        hard_cells=[*first.hard_cells, *second.hard_cells],
        works=[*first.works, *second.works],
        machines=[*first.machines, *second.machines],
        warnings=[*first.warnings, *second.warnings],
        dismantled=[*first.dismantled, *second.dismantled],
        stats=stats,
        leftovers=Leftovers(
            rows=[*first.leftovers.rows, *second.leftovers.rows],
            gaps=[*first.leftovers.gaps, *second.leftovers.gaps],
            sheets=[*first.leftovers.sheets, *second.leftovers.sheets],
        ),
    )


def _extract_tech_part(doc: Any, path: Path, llm: Any) -> ExtractResult:
    """Техническая часть DOCX: таблицы, затем явные поставки из текста без дублей таблиц."""
    tables = extract_docx(doc, path, llm)
    text = tz_text.extract(doc, path, llm)
    text.positions = tz_text.drop_table_duplicates(text.positions, tables.positions)
    return _merge_results(tables, text)


def _extract_pdf(doc: Any, path: Path, llm: Any, ocr: Any) -> ExtractResult:
    """Спецификации PDF; в томе сметы со спецификацией внутри читаются и сами сметы."""
    found = pdf_spec.extract(doc, path, llm, ocr=ocr)
    if doc.section != ESTIMATE_KEY:
        return found
    return _merge_results(found, estimate.extract(doc, path))


def _extract_docx_jobs(doc: Any, path: Path, llm: Any) -> ExtractResult:
    """Только работы и машины документа Word: оборудование в нём упомянуто, но не заказано."""
    found = extract_docx(doc, path, None)
    return ExtractResult(works=found.works, machines=found.machines, warnings=found.warnings)


def _extractor(doc_type: DocType, ext: str, ocr: Any = None):
    """Функция разбора ``(doc, path, llm)`` для типа документа или ``None``."""
    if doc_type is DocType.VOR and ext in _VOR_EXTS:
        return extract_vor
    if doc_type is DocType.TECH_PART and ext in _DOCX_EXTS:
        return _extract_tech_part
    if doc_type is DocType.SPEC_DRAWING and ext in _DOCX_EXTS:
        return extract_docx
    if doc_type in (DocType.SPEC_DRAWING, DocType.VOR) and ext in _PDF_EXTS:
        return lambda doc, path, llm: _extract_pdf(doc, path, llm, ocr)
    if doc_type is DocType.QUESTIONNAIRE and ext in _PDF_EXTS:
        return lambda doc, path, llm: questionnaire.extract(doc, path, llm, ocr=ocr)
    if doc_type is DocType.ESTIMATE and ext in _ESTIMATE_EXTS:
        return lambda doc, path, llm: estimate.extract(doc, path)
    if doc_type in (DocType.PROJECT_SECTION, DocType.PNR_PROGRAM):
        if ext in _PDF_EXTS:
            return lambda doc, path, llm: pdf_spec.extract(doc.model_copy(update={"jobs_only": True}), path)
        if ext in _DOCX_EXTS:
            return _extract_docx_jobs
    return None


def is_supported(doc_type: DocType, ext: str) -> bool:
    """Разбирается ли документ такого типа с таким расширением.

    Args:
        doc_type: Тип документа из описи.
        ext: Расширение пути документа.

    Returns:
        ``True``, если для пары «тип, расширение» есть экстрактор.
    """
    return _extractor(doc_type, ext) is not None


def _left_cell(cell: HardCell, path: str) -> LeftRow:
    """Неразобранная ячейка с материалами как строка «Не разобрано»."""
    text = " | ".join(part for part in (cell.work_name, cell.text) if part)
    return LeftRow(
        text=snippet(text),
        reason=_HARD_CELL,
        file=cell.file or path,
        sheet=cell.sheet,
        table=cell.table,
        row=cell.row,
    )


def _source_key(source: SourceRef) -> tuple[str, str | None, int | None, int | None, int | None]:
    """Ключ источника: все поля ``SourceRef``, идентифицирующие расположение."""
    return (source.file, source.sheet, source.page, source.row, source.table)


def _dedup_key(position: Position) -> tuple:
    """Ключ точного дубликата: имя, марка, единица, количество и все источники.

    Источники собираются в ``frozenset``: набор не зависит от порядка и не
    сравнивает элементы между собой, поэтому ``None`` в ``sheet``/``page``/
    ``row``/``table`` не приводит к ``TypeError``.
    """
    return (
        norm_text(position.name),
        position.mark or "",
        position.unit or "",
        position.quantity,
        frozenset(_source_key(s) for s in position.sources),
    )


def _dedup(positions: list[Position]) -> list[Position]:
    """Удалить точные дубликаты позиций одного документа, сохранив порядок первых вхождений.

    Дубликатом считаются позиции с одинаковыми ``norm_text(name)``, ``mark``,
    ``unit``, ``quantity`` и полным набором источников (``file``, ``sheet``,
    ``page``, ``row``, ``table``). Разные строки документа (разные работы ВОР,
    разные строки таблицы) не объединяются и не суммируются — слиятие происходит
    на более позднем этапе.
    """
    seen: set[tuple] = set()
    result: list[Position] = []
    for position in positions:
        key = _dedup_key(position)
        if key not in seen:
            seen.add(key)
            result.append(position)
    return result


def _head(path: Path) -> str:
    """Начало текста документа; по нему узнаётся объект, поэтому ошибка чтения не мешает разбору."""
    try:
        return extract_head(path)
    except Exception:  # noqa: BLE001 - о нечитаемом файле уже сказала опись.
        return ""


def _write_json_list(path: Path, items: list[BaseModel]) -> None:
    """Записать список моделей в JSON-файл ``path`` (тот же стиль, что и у ``works.json``)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            [item.model_dump() for item in items], ensure_ascii=False, indent=2
        )
        + "\n",
        encoding="utf-8",
    )


def _save_results(
    slug: str,
    wd: Path,
    positions: list[Position],
    works: list[WorkItem],
    machines: list[MachineItem],
    unparsed: list[HardCell],
    dismantled: list[Position],
    leftovers: Leftovers,
    report_rows: list[list[str]],
    warnings: list[str],
) -> list[str]:
    """Записать результаты прогона и вернуть пути записанных файлов."""
    saved: list[str] = []

    positions_path = wd / POSITIONS_NAME
    save_positions(
        positions_path,
        PositionList(tender=slug, origin="pipeline", positions=positions),
    )
    saved.append(str(positions_path))

    works_path = wd / WORKS_NAME
    _write_json_list(works_path, works)
    saved.append(str(works_path))

    machines_path = wd / MACHINES_NAME
    _write_json_list(machines_path, machines)
    saved.append(str(machines_path))

    xlsx_path = wd / POSITIONS_XLSX_NAME
    export_mat_xlsx(positions, xlsx_path)
    saved.append(str(xlsx_path))

    unparsed_path = wd / UNPARSED_NAME
    if unparsed:
        write_unparsed(unparsed, unparsed_path)
        saved.append(str(unparsed_path))
    elif unparsed_path.exists():
        unparsed_path.unlink()

    dismantled_path = wd / DISMANTLED_NAME
    _write_json_list(dismantled_path, dismantled)
    saved.append(str(dismantled_path))

    leftovers_path = wd / LEFTOVERS_NAME
    leftovers_path.write_text(leftovers.model_dump_json(indent=2) + "\n", encoding="utf-8")
    saved.append(str(leftovers_path))

    report_path = wd / REPORT_NAME
    _write_report(report_path, slug, report_rows, warnings)
    saved.append(str(report_path))

    return saved


_REPORT_HEADER = [
    "документ",
    "страниц",
    "таблиц",
    "позиций",
    "демонтаж",
    "отброшено проверкой",
    "OCR-страниц",
    "вызовов LLM",
    "время, с",
]


def _write_report(path: Path, slug: str, rows: list[list[str]], warnings: list[str]) -> None:
    """Записать ``extract_report.md``: таблица по документам и все предупреждения."""

    def cell(value: str) -> str:
        return value.replace("|", "\\|")

    lines = [
        f"# Отчёт извлечения: {slug}",
        "",
        "| " + " | ".join(_REPORT_HEADER) + " |",
        "|" + "---|" * len(_REPORT_HEADER),
    ]
    lines.extend("| " + " | ".join(cell(value) for value in row) + " |" for row in rows)
    lines += ["", "## Предупреждения", ""]
    if warnings:
        lines.extend(f"- {warning}" for warning in warnings)
    else:
        lines.append("Нет.")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def validate_only(wd: Path, inventory: Inventory, only: str) -> None:
    docs = [doc for doc in inventory.documents if doc.path == only]
    root = (wd / "files").resolve()
    path = (root / only).resolve()
    if (len(docs) != 1 or not docs[0].relevant or Path(only).is_absolute()
            or ".." in Path(only).parts or not path.is_relative_to(root) or not path.is_file()):
        raise ValueError(f"--only: нужен точный путь одного доступного документа из описи: {only!r}")
    if not is_supported(docs[0].doc_type, _suffix(only)):
        raise ValueError(f"--only: тип документа не поддерживается: {only}")


def run_extract(
    slug: str,
    llm: LLMClient | None = None,
    only: str | None = None,
    ocr: Any = None,
    on_progress: Callable[[int, int, str], None] | None = None,
) -> ExtractSummary:
    """Разобрать все релевантные документы пакета тендера ``slug``.

    Args:
        slug: Имя тендера (каталог внутри ``<data_dir>/work``).
        llm: Клиент LLM для разбора «трудных» ячеек или ``None``.
        only: Путь документа (как в описи), который нужно разобрать; остальные
            пропускаются.
        ocr: OCR для страниц-сканов (:class:`tender.pdf.ocr.CachedOcr`) или ``None``.
        on_progress: Вызывается перед разбором каждого документа: номер документа
            (с 1), общее число разбираемых документов и путь документа.

    Returns:
        :class:`ExtractSummary` с перечнем позиций, отчётом и путями файлов.

    Raises:
        NoInventoryError: В рабочем каталоге нет ``inventory.json``.
    """
    wd = work_dir(slug)
    if not (wd / INVENTORY_NAME).is_file():
        raise NoInventoryError(str(wd / INVENTORY_NAME))
    with inventory_lock(wd):
        return _extract_locked(slug, wd, llm, only, ocr, on_progress)


def _extract_locked(
    slug: str,
    wd: Path,
    llm: LLMClient | None,
    only: str | None,
    ocr: Any,
    on_progress: Callable[[int, int, str], None] | None,
) -> ExtractSummary:
    started = time.monotonic()
    inventory = load_inventory(wd / INVENTORY_NAME)
    if not copies_match(inventory, wd):
        raise ValueError("Рабочие копии не совпадают с описью. Повторите подготовку пакета.")
    check_ready(wd)
    if only is not None:
        validate_only(wd, inventory, only)
    files_dir = wd / "files"
    replacing = only is None and any((wd / name).exists() for name in (POSITIONS_NAME, "result.json"))

    # Документы, которые действительно разбираются: они и дают знаменатель прогресса.
    todo = [doc for doc in inventory.documents if doc.relevant and (only is None or doc.path == only)]
    if replacing:
        for doc in todo:
            if is_supported(doc.doc_type, _suffix(doc.path)) and not (files_dir / doc.path).is_file():
                raise ValueError(f"Нет файла {doc.path}. Повторите подготовку пакета.")
    total = len(todo)
    done = 0

    summary = ExtractSummary()
    positions: list[Position] = []
    works: list[WorkItem] = []
    machines: list[MachineItem] = []
    unparsed: list[HardCell] = []
    dismantled: list[Position] = []
    leftovers = Leftovers()
    report_rows: list[list[str]] = []

    if only is None:
        for doc in inventory.documents:
            from tender.pdf.alternate import review_scans
            if warning := review_scans(doc):
                summary.warnings.append(warning)
            unreadable = unreadable_text(doc.path)
            if unreadable is not None:
                summary.warnings.append(_with_path(doc.path, unreadable))

    for doc in inventory.documents:
        if only is not None and doc.path != only:
            continue
        if not doc.relevant:
            continue

        done += 1
        if on_progress is not None:
            on_progress(done, total, doc.path)

        ext = _suffix(doc.path)
        extractor = _extractor(doc.doc_type, ext, ocr)
        if extractor is None:
            summary.report.append(f"{doc.path}: {_UNSUPPORTED}")
            if unreadable_text(doc.path) is None:
                summary.warnings.append(
                    f"{doc.path}: участвует, но не разбирается: {doc.doc_type.value}, {ext}"
                )
            continue

        doc_started = time.perf_counter()
        try:
            result: ExtractResult = extractor(doc, files_dir / doc.path, llm)
        except Exception as error:  # noqa: BLE001 - ошибка одного документа не роняет прогон
            if replacing or only is not None:
                raise ValueError(f"{doc.path}: ошибка извлечения: {error}") from error
            summary.warnings.append(f"{doc.path}: ошибка извлечения: {error}")
            continue

        summary.warnings.extend(_with_path(doc.path, text) for text in result.warnings)
        summary.hard_cells += len(result.hard_cells)

        cells = extract_hard_cells(result.hard_cells, llm)
        summary.llm_calls += cells.calls
        summary.warnings.extend(_with_path(doc.path, text) for text in cells.warnings)
        unparsed.extend(cells.unparsed)
        leftovers.add(result.leftovers)
        leftovers.rows.extend(_left_cell(cell, doc.path) for cell in cells.unparsed)

        doc_positions = _dedup([*result.positions, *cells.positions])
        positions.extend(doc_positions)
        works.extend(result.works)
        machines.extend(result.machines)

        dismantled.extend(result.dismantled)

        stats = result.stats
        summary.llm_calls += stats.get("llm_calls", 0)
        summary.dismantled += len(result.dismantled)
        summary.ocr_pages += stats.get("ocr_pages", 0)
        summary.dropped += stats.get("dropped", 0)
        report_rows.append(
            [
                doc.path,
                str(stats.get("pages", 0)),
                str(stats.get("tables", 0)),
                str(len(doc_positions)),
                str(len(result.dismantled)),
                str(stats.get("dropped", 0)),
                str(stats.get("ocr_pages", 0)),
                str(stats.get("llm_calls", 0) + cells.calls),
                f"{time.perf_counter() - doc_started:.1f}",
            ]
        )

        summary.per_doc[doc.path] = len(doc_positions)
        summary.report.append(f"{doc.path}: {len(doc_positions)} позиций")

    # Объекты бывают названы только в файле без таблиц, например в техническом задании.
    texts = [doc.path for doc in inventory.documents if doc.doc_type is not DocType.ANSWER_BOOK]
    heads = {file: _head(files_dir / file) for file in texts}
    summary.warnings.extend(assign_sites([*positions, *works, *machines, *dismantled], heads))

    summary.positions = len(positions)
    summary.works = len(works)
    summary.machines = len(machines)
    summary.unparsed = len(unparsed)
    summary.left = len(leftovers.rows)
    if replacing and not positions:
        raise ValueError("Повторное извлечение пусто. Сохранена предыдущая версия.")
    with TemporaryDirectory(dir=wd) as tmp:
        stage = Path(tmp)
        paths = _save_results(
            slug, stage, positions, works, machines, unparsed, dismantled, leftovers,
            report_rows, summary.warnings,
        )
        dest = wd
        if only is not None:
            dest = wd / "diagnostics" / uuid4().hex
            dest.parent.mkdir(exist_ok=True)
            stage.rename(dest)
        else:
            changes = {name: stage / name if (stage / name).exists() else None for name in EXTRACT}
            (stage / PENDING).write_text(uuid4().hex, encoding="ascii")
            changes[PENDING] = stage / PENDING
            publish(wd, changes)
        summary.saved = [str(dest / Path(path).name) for path in paths]
    summary.duration_s = time.monotonic() - started
    return summary

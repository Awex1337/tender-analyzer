"""Сборка описи пакета тендера: распаковка, конвертация, признаки и классификация.

Модуль собирает :class:`~tender.ingest.inventory.Inventory` из сырой папки
пакета тендера. LLM не используется: типы документов определяются
детерминированными правилами (:mod:`tender.ingest.classify`).

Сырая папка только читается: все изменения вносятся в рабочую папку, где рядом
с сырьём создаётся подпапка ``files``.
"""

from __future__ import annotations

import shutil
from collections import Counter
from datetime import datetime
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory

from tender.ingest.classify import RULES_VERSION, SECTION_RULE, classify, find_section, is_relevant, section_unclear
from tender.ingest.convert import ConversionResult, convert_all
from tender.ingest.dedup import USE_FULL, USE_JOBS, USE_SECTION, mark_answer_books, mark_duplicates
from tender.ingest.formats import unreadable_text
from tender.ingest.inventory import (
    INGEST_PENDING,
    DocType,
    DocumentRecord,
    Inventory,
    copies_match,
    load_inventory,
    save_inventory,
    sha256_file,
)
from tender.ingest.names import is_service_path
from tender.ingest.overrides import (
    OVERRIDES_NAME,
    apply_overrides,
    chosen_paths,
    matching_overrides,
    reads_whole,
)
from tender.ingest.pdf_features import analyze_pdf
from tender.ingest.sections import ESTIMATE_KEY, SECTIONS, Search
from tender.ingest.textinfo import extract_head
from tender.pdf.spec_pages import find_spec_pages
from tender.sites import path_sites
from tender.storage_lock import inventory_lock, storage_lock
from tender.ingest.unpack import (
    ARCHIVE_EXTS,
    is_office_temp,
    remove_office_temp,
    unpack_all,
)

__all__ = ["NO_TECH_PART", "build_inventory", "format_table"]

# Имя файла описи внутри рабочей папки.
_INVENTORY_NAME = "inventory.json"

# Подпапки рабочей папки.
_FILES_DIRNAME = "files"
_LOGS_DIRNAME = "logs"

# Расширения, для которых читается начало текста документа.
_TEXT_EXTS = frozenset({".docx", ".xlsx", ".xlsm"})

# Типы PDF, внутри которых ищутся спецификации: сам по себе такой документ не читается.
_SEARCHED_TYPES = frozenset({DocType.UNKNOWN, DocType.PROJECT_SECTION})

# Форматы, в которых ищутся таблицы работ и машин.
_JOBS_EXTS = frozenset({".pdf", ".docx"})
_ESTIMATE_EXTS = _JOBS_EXTS | {".xlsx", ".xlsm"}

# Ширина столбцов текстовой таблицы: файл, тип, relevant, дубль, скан, кодировка.
_COLUMNS = (36, 14, 8, 24, 12, 12)

# Заголовки столбцов текстовой таблицы.
_HEADERS = ("файл", "тип", "relevant", "дубль", "скан", "кодировка")

# Предупреждение описи о неполном пакете.
NO_TECH_PART = "в пакете нет технической части: часть позиций может быть только в ней"

# Подпись столбца предупреждений: всегда последний, поэтому не ограничивается.
_WARNINGS_HEADER = "предупреждения"


def _is_inside(child: Path, parent: Path) -> bool:
    """True, когда ``child`` совпадает с ``parent`` или лежит внутри него."""
    resolved_child = child.resolve()
    resolved_parent = parent.resolve()
    return resolved_child == resolved_parent or resolved_parent in resolved_child.parents


def _relative(root: Path, path: Path) -> str:
    """Путь ``path`` относительно ``root`` в posix-виде."""
    return path.relative_to(root).as_posix()


def _read_head(path: Path, ext: str, record: DocumentRecord) -> str:
    """Начало текста документа; ошибки чтения уходят в ``record.warnings``."""
    if ext in _TEXT_EXTS:
        try:
            return extract_head(path, warnings=record.warnings)
        except Exception as error:  # noqa: BLE001 - обход описи не должен падать.
            record.warnings.append(f"не удалось прочитать: {error}")
            return ""
    return ""


def _pdf_head(path: Path, record: DocumentRecord, table_pages: dict[str, list[int]]) -> str:
    """Признаки и голова текста PDF: один разбор файла на запись описи.

    Признаки пишутся в ``record``, ошибки чтения уходят в его предупреждения, а
    страницы, где может быть спецификация, — в ``table_pages`` по пути записи.
    """
    try:
        features = analyze_pdf(path)
    except Exception as error:  # noqa: BLE001 - обход описи не должен падать.
        record.warnings.append(f"не удалось прочитать PDF: {error}")
        return ""

    record.pages = features.pages
    record.has_text_layer = features.has_text_layer
    record.scan_pages = sorted(set(features.scan_pages) | set(features.broken_text_pages))
    if features.broken_text_pages:
        pages = ",".join(str(number) for number in features.broken_text_pages)
        record.warnings.append(
            f"текстовый слой без кириллицы (стр. {pages}) — страницы отданы на OCR как сканы"
        )
    record.mojibake_ratio = features.mojibake_ratio
    record.needs_encoding_fix = features.needs_encoding_fix
    table_pages[record.path] = features.table_pages
    return features.head


def _collect_records(
    files: Path, arch_warn: dict[str, list[str]]
) -> tuple[list[DocumentRecord], dict[str, str], dict[str, list[int]]]:
    """Записи описи по всем файлам ``files``, головы их текста и страницы с таблицами по posix-пути."""
    records: list[DocumentRecord] = []
    heads: dict[str, str] = {}
    table_pages: dict[str, list[int]] = {}

    for candidate in sorted(files.rglob("*")):
        if not candidate.is_file() or is_office_temp(candidate.name):
            continue

        rel = _relative(files, candidate)
        if is_service_path(rel):
            continue
        ext = candidate.suffix.lower()
        record = DocumentRecord(
            path=rel,
            ext=ext,
            size=candidate.stat().st_size,
            sha256=sha256_file(candidate),
        )

        unreadable = unreadable_text(rel)
        if unreadable is not None:
            record.warnings.append(unreadable)
        if ext in ARCHIVE_EXTS:
            record.warnings.extend(arch_warn.get(rel, []))
        if ext == ".pdf":
            heads[rel] = _pdf_head(candidate, record, table_pages)
        else:
            heads[rel] = _read_head(candidate, ext, record)
        records.append(record)

    return records, heads, table_pages


def _apply_conversions(records: list[DocumentRecord], conversions: list[ConversionResult]) -> None:
    """Связать исходники и результаты конвертации в записях описи."""
    by_path = {record.path: record for record in records}

    for result in conversions:
        source = by_path.get(result.source)
        if source is None:
            continue
        if result.target is not None:
            source.converted_to = result.target
            target = by_path.get(result.target)
            if target is not None:
                target.converted_from = result.source
        if result.warning:
            source.status = "not_converted"
            source.warnings.append(result.warning)


def _classify_records(records: list[DocumentRecord], heads: dict[str, str]) -> None:
    """Проставить тип и причину по имени файла и началу текста."""
    for record in records:
        if record.doc_type == DocType.ANSWER_BOOK:
            continue
        stem, head = PurePosixPath(record.path).stem, heads.get(record.path, "")
        record.doc_type, record.doc_type_reason = classify(stem, record.ext, head)
        section = find_section(stem, head, record.doc_type)
        record.section = section.key if section else None
        record.section_unclear = section_unclear(stem, head, section)


def _find_hidden_specs(
    records: list[DocumentRecord], files: Path, table_pages: dict[str, list[int]]
) -> None:
    """Найти спецификации внутри PDF с неизвестным типом и внутри томов проекта.

    Такой документ становится нужным, но разбираются в нём только найденные страницы.
    Одинаковые файлы проверяются один раз. Ошибка чтения уходит в предупреждения записи.
    Если спецификации нет, запоминаются страницы с таблицами, похожими на поставку:
    о них программа скажет человеку.
    """
    known: dict[str, tuple[list[int], list[int]]] = {}
    for record in records:
        if record.doc_type not in _SEARCHED_TYPES or not table_pages.get(record.path):
            continue
        if record.sha256 not in known:
            try:
                unsure: list[int] = []
                pages = find_spec_pages(
                    files / record.path, table_pages[record.path], record.warnings, unsure
                )
                known[record.sha256] = (pages, unsure)
            except Exception as error:  # noqa: BLE001 - обход описи не должен падать.
                record.warnings.append(f"не удалось проверить таблицы: {error}")
                continue
        pages, unsure = known[record.sha256]
        if not pages:
            record.other_table_pages = list(unsure)
            continue
        listed = ", ".join(str(number) for number in pages)
        record.doc_type = DocType.SPEC_DRAWING
        record.doc_type_reason = "правило 12: спецификация внутри документа"
        record.spec_pages = list(pages)
        record.other_table_pages = [n for n in table_pages[record.path] if n not in pages]
        record.warnings.append(f"разбираются только спецификации: стр. {listed}")


def _mark_jobs_only(records: list[DocumentRecord], table_pages: dict[str, list[int]]) -> None:
    """Отметить документы, где спецификаций нет, но бывают таблицы работ и машин.

    Это сметы, программа пусконаладочных работ и разделы, в которых искать есть что
    (:class:`~tender.ingest.sections.Search`).
    """
    for record in records:
        section = SECTIONS.get(record.section or "")
        if record.doc_type is DocType.PROJECT_SECTION and record.section == ESTIMATE_KEY:
            # Спецификации внутри не нашлось, значит это и правда смета.
            record.doc_type = DocType.ESTIMATE
        if record.doc_type is DocType.ESTIMATE:
            record.jobs_only = record.ext in _ESTIMATE_EXTS
            continue
        wanted = record.doc_type is DocType.PNR_PROGRAM or (
            record.doc_type is DocType.PROJECT_SECTION
            and section is not None
            and section.search is not Search.NONE
        )
        if wanted and record.ext in _JOBS_EXTS:
            record.jobs_only = True
            record.other_table_pages = list(table_pages.get(record.path, []))


def _mark_relevant(records: list[DocumentRecord]) -> None:
    """Отметить записи, участвующие в сверке с эталоном."""
    for record in records:
        record.relevant = (is_relevant(record.doc_type) or record.jobs_only) and (
            record.duplicate_of is None
            and record.converted_to is None
            and record.status == "ok"
        )


UNVERIFIED = "Не удалось подтвердить актуальность описи. Проверьте доступность исходных файлов."


class UnverifiedInventory(FileNotFoundError):
    """Сохранённая опись есть, а сверить её с исходниками невозможно."""


def _raw_hashes(raw: Path) -> dict[str, str]:
    """Обход с отказом при недоступной подпапке, без распакованных и созданных файлов."""
    def fail(error: OSError) -> None:
        raise error

    hashes = {}
    for folder, _, names in raw.walk(on_error=fail):
        for name in names:
            path = folder / name
            rel = _relative(raw, path)
            if not is_office_temp(name) and not is_service_path(rel):
                hashes[rel] = sha256_file(path)
    return hashes


def inventory_warning(inv: Inventory, raw: Path, work: Path) -> str | None:
    """Проверка без записи и без запуска извлечения."""
    try:
        hashes = _raw_hashes(raw)
    except OSError:
        return UNVERIFIED
    if not hashes and inv.documents:
        return UNVERIFIED
    if inv.rules_version != RULES_VERSION:
        return "Опись собрана по другой версии правил."
    if inv.raw_hashes is None:
        return "В описи нет списка исходных файлов для проверки."
    if hashes != inv.raw_hashes:
        return "Состав или содержимое исходных файлов изменились."
    if not copies_match(inv, work):
        return "Рабочие копии не совпадают с описью."
    return None


def _recover_inventory(work: Path) -> None:
    """Под storage_lock и inventory_lock. Каждый шаг повторяем даже после остановки процесса."""
    pending = work / INGEST_PENDING
    if not pending.exists():
        return
    staged = pending / _FILES_DIRNAME
    current = work / _FILES_DIRNAME
    backup = pending / "previous"
    expected = (pending / "ready").read_text(encoding="ascii")
    # До атомарной замены JSON прежняя опись остаётся на месте. После замены
    # подготовленного JSON уже нет, даже если replace не успел вернуть управление.
    if (pending / _INVENTORY_NAME).exists():
        if not staged.exists():
            current.rename(staged)
        if backup.exists():
            backup.rename(current)
    elif not current.is_dir() or sha256_file(work / _INVENTORY_NAME) != expected:
        raise ValueError("Нельзя подтвердить запись описи. Сохраните папку .ingest-pending для восстановления.")

    # Сначала снимаем признак незавершённой записи одним переименованием.
    # Только теперь очистка временной папки безопасна.
    with TemporaryDirectory(dir=work, prefix=".ingest-done-") as folder:
        pending.rename(Path(folder) / "finished")


def _publish_inventory(work: Path, stage: Path) -> None:
    """Резерв не принадлежит TemporaryDirectory до завершения публикации или отката."""
    pending = work / INGEST_PENDING
    current = work / _FILES_DIRNAME
    (stage / "ready").write_text(sha256_file(stage / _INVENTORY_NAME), encoding="ascii")
    stage.rename(pending)
    try:
        if current.exists():
            current.rename(pending / "previous")
        (pending / _FILES_DIRNAME).rename(current)
        (pending / _INVENTORY_NAME).replace(work / _INVENTORY_NAME)
    finally:
        _recover_inventory(work)


def build_inventory(raw_dir: Path, work_dir: Path, slug: str, keep: bool = False) -> Inventory:
    """Собрать опись пакета тендера из сырой папки ``raw_dir``.

    Сырьё копируется в ``work_dir/files``, поэтому исходная папка не изменяется.
    При ``keep`` повторно используется только проверенная опись.

    Args:
        raw_dir: Папка с сырыми файлами пакета тендера.
        work_dir: Рабочая папка; не должна лежать внутри ``raw_dir``.
        slug: Имя тендера, попадает в поле ``tender`` описи.
        keep: Использовать актуальную опись.

    Returns:
        Готовая опись, сохранённая в ``work_dir/inventory.json``.

    Raises:
        FileNotFoundError: ``raw_dir`` не существует или не является папкой.
        ValueError: ``work_dir`` лежит внутри ``raw_dir``.
        UnpackError: Превышен лимит объёма распаковки архивов.
    """
    raw = Path(raw_dir)
    work = Path(work_dir)
    inv_path = work / _INVENTORY_NAME

    if (work / INGEST_PENDING).exists():
        with storage_lock(), inventory_lock(work):
            _recover_inventory(work)

    if keep and inv_path.is_file():
        existing = load_inventory(inv_path)
        warning = inventory_warning(existing, raw, work)
        if warning == UNVERIFIED:
            raise UnverifiedInventory(UNVERIFIED)
        if not warning and existing.tender == slug:
            return existing

    if not raw.is_dir():
        if inv_path.is_file():
            raise UnverifiedInventory(UNVERIFIED)
        raise FileNotFoundError(f"сырая папка не найдена: {raw}")
    if _is_inside(work, raw):
        raise ValueError(f"рабочая папка не может лежать внутри сырой: {work}")

    work.mkdir(parents=True, exist_ok=True)
    (work / _LOGS_DIRNAME).mkdir(exist_ok=True)
    with TemporaryDirectory(dir=work, prefix=".ingest-") as folder:
        stage = Path(folder) / "next"
        files = stage / _FILES_DIRNAME
        try:
            shutil.copytree(raw, files)
            hashes = _raw_hashes(files)
        except OSError as error:
            if inv_path.is_file():
                raise UnverifiedInventory(f"{UNVERIFIED} {error}") from error
            raise
        records, heads, found = _scan_inventory(files)
        with storage_lock(), inventory_lock(work):
            _recover_inventory(work)
            current = work / _FILES_DIRNAME
            if not hashes and (
                (inv_path.is_file() and load_inventory(inv_path).documents)
                or (current.is_dir() and any(current.iterdir()))
                or any((work / name).is_file() for name in (OVERRIDES_NAME, "result.json", "edits.json"))
            ):
                raise UnverifiedInventory(UNVERIFIED)
            inv = _finish_inventory(work, slug, records, heads, found)
            inv.raw_hashes = hashes
            save_inventory(inv, stage / _INVENTORY_NAME)
            _publish_inventory(work, stage)
        return inv


def _scan_inventory(files: Path) -> tuple[list[DocumentRecord], dict[str, str], bool]:
    remove_office_temp(files)
    arch_warn = unpack_all(files)
    conversions = convert_all(files)

    records, heads, table_pages = _collect_records(files, arch_warn)
    _apply_conversions(records, conversions)

    found = mark_answer_books(records, files)
    _classify_records(records, heads)
    _find_hidden_specs(records, files, table_pages)
    _mark_jobs_only(records, table_pages)
    return records, heads, found


def _finish_inventory(
    work: Path, slug: str, records: list[DocumentRecord], heads: dict[str, str], found: bool
) -> Inventory:
    # Читать ручной выбор и публиковать опись под одной блокировкой с интерфейсом.
    from tender.extract.run import is_supported

    overrides, warnings = matching_overrides(work, records, slug)
    chosen = chosen_paths(overrides)

    def useful(record: DocumentRecord) -> int:
        """Насколько полно программа разберёт документ; тип, заданный человеком, важнее своего.

        Раздел в Word читается, потому что искать в нём спецификации нечем. Поэтому PDF,
        который читается ради оборудования, важнее, а поиск одних работ стоит последним.
        """
        manual = overrides[record.path].doc_type if record.path in chosen else None
        doc_type = manual or record.doc_type
        if manual is None and record.path in chosen and reads_whole(record):
            # Отмеченный файл читается и так: копия, которую программа узнала сама, важнее.
            return USE_SECTION
        if not is_supported(doc_type, record.ext):
            return 0
        if manual is None and record.jobs_only:
            return USE_JOBS
        if not is_relevant(doc_type):
            return 0
        by_section = manual is None and record.doc_type_reason.startswith(SECTION_RULE)
        return USE_SECTION if by_section else USE_FULL

    mark_duplicates(records, useful, chosen, path_sites(heads))
    _mark_relevant(records)

    inv = Inventory(
        tender=slug,
        created_at=datetime.now(),
        documents=records,
        warnings=warnings,
        rules_version=RULES_VERSION,
    )
    if found:
        inv.warnings.append("в raw лежит книга расчёта — ей место рядом с raw")

    inv = apply_overrides(inv, overrides)
    # Импорт внутри функции: проверка состава сама зависит от описи.
    from tender.composition import check_composition

    if not check_composition(inv).has_tech_part:
        inv.warnings.append(NO_TECH_PART)

    return inv


def _scan_cell(record: DocumentRecord) -> str:
    """Признак скана: весь документ, конкретные страницы или пусто."""
    if record.has_text_layer is False:
        return "весь"
    if record.scan_pages:
        return "стр. " + ",".join(str(number) for number in record.scan_pages)
    return ""


def _row(record: DocumentRecord) -> list[str]:
    """Ячейки строки таблицы по одной записи описи."""
    return [
        record.path,
        record.doc_type.value,
        "да" if record.relevant else "нет",
        record.duplicate_of or "",
        _scan_cell(record),
        "кракозябры" if record.needs_encoding_fix else "",
        "; ".join(record.warnings),
    ]


def _unread_lines(inv: Inventory) -> list[str]:
    """Строки «файл: причина» о документах, которые программа не прочтёт или не узнала."""
    from tender.composition import check_composition

    found = check_composition(inv)
    lines = [f"  - {item.title}: {item.reason}" for item in found.unread]
    lines += [
        f"  - {item.title}: программа не поняла, что это, документ не участвует"
        for item in found.unknown
        if not item.will_read
    ]
    return ["Не будут прочитаны:", *lines] if lines else []


def format_table(inv: Inventory) -> str:
    """Текстовая таблица описи без внешних библиотек.

    Args:
        inv: Опись пакета тендера.

    Returns:
        Таблица документов, итог по типам, число релевантных документов,
        предупреждения самой описи и список непрочитанных документов с причиной.
    """
    rows = [_row(record) for record in inv.documents]

    widths = list(_COLUMNS) + [0]
    for cells in rows:
        for index, cell in enumerate(cells):
            widths[index] = max(widths[index], len(cell))

    headers = (*_HEADERS, _WARNINGS_HEADER)
    lines = [" | ".join(header.ljust(width) for header, width in zip(headers, widths))]
    lines.append("-+-".join("-" * width for width in widths))
    for cells in rows:
        lines.append(" | ".join(cell.ljust(width) for cell, width in zip(cells, widths)))

    by_type = Counter(record.doc_type.value for record in inv.documents)
    relevant = sum(1 for record in inv.documents if record.relevant)

    lines.append("")
    lines.append(f"Итого документов: {len(inv.documents)}")
    for doc_type in sorted(by_type):
        lines.append(f"  {doc_type}: {by_type[doc_type]}")
    lines.append(f"Релевантных для сверки: {relevant}")
    if inv.warnings:
        lines.append("Предупреждения описи:")
        for warning in inv.warnings:
            lines.append(f"  - {warning}")
    lines.extend(_unread_lines(inv))

    return "\n".join(lines)

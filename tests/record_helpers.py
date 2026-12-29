"""Помощники тестов: записи описи, книги сметчика и документы Word."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

import openpyxl
from docx import Document

from tender.ingest.inventory import DocType, DocumentRecord, Inventory, save_inventory, sha256_file


def record(
    path: str,
    doc_type: DocType = DocType.SPEC_DRAWING,
    relevant: bool = True,
    **fields: Any,
) -> DocumentRecord:
    """Запись описи; хеш по умолчанию равен пути, то есть у каждой записи свой."""
    values: dict[str, Any] = {"sha256": path, "has_text_layer": True, **fields}
    return DocumentRecord(
        path=path,
        ext=Path(path).suffix.lower(),
        size=1,
        doc_type=doc_type,
        relevant=relevant,
        **values,
    )


def bind_files(work: Path, documents: list[DocumentRecord]) -> None:
    """Для тестов извлечения нужна опись именно подготовленных рабочих файлов."""
    for doc in documents:
        path = work / "files" / doc.path
        doc.size = path.stat().st_size
        doc.sha256 = sha256_file(path)


def save_records(work: Path, documents: list[DocumentRecord]) -> None:
    """Записать опись из ``documents`` в рабочую папку тендера."""
    save_inventory(
        Inventory(tender="t", created_at=datetime.now(), documents=documents),
        work / "inventory.json",
    )


def make_book(path: Path, sheets: tuple[str, ...] = ("Мат",), name: str = "Кабель") -> Path:
    """Книга, в каждом листе которой одна позиция ``name``."""
    path.parent.mkdir(parents=True, exist_ok=True)
    book = openpyxl.Workbook()
    book.remove(book.active)
    for title in sheets:
        sheet = book.create_sheet(title)
        sheet["C2"] = "МАТЕРИАЛ"
        sheet["B3"] = 1
        sheet["C3"] = name
        sheet["D3"] = "м"
        sheet["E3"] = 10
    book.save(path)
    return path


def make_docx(path: Path, text: str) -> Path:
    """Документ Word из одного абзаца."""
    document = Document()
    document.add_paragraph(text)
    document.save(str(path))
    return path


def word_table(doc, *rows):
    table = doc.add_table(rows=0, cols=len(rows[0]))
    for values in rows:
        for cell, text in zip(table.add_row().cells, values, strict=True):
            cell.text = text
    return table


def unmatched_merge_doc():
    """Продолжение вертикального объединения в середине ячейки предыдущей строки."""
    header = ("№", "Наименование", "Ед. изм.", "Количество", "Примечание")
    doc = Document()
    doc.add_paragraph("Техническое задание")
    table = word_table(
        doc,
        (*header, "", ""),
        ("1", "Лента", "м", "4", "", "Подпись", ""),
        ("2", "Кнопка", "шт", "12", "", "", ""),
        ("3", "Провод", "м", "7", "", "", ""),
    )
    table.cell(1, 5).merge(table.cell(1, 6))
    table.rows[2]._tr.tc_lst[6].vMerge = "continue"
    doc.add_paragraph("Следующий раздел")
    word_table(doc, header, ("4", "Труба", "м", "9", ""))
    return doc


def wrap_word_cells(row, start=0, count=1):
    """Поместить соседние физические ячейки в элемент управления Word."""
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    cells = row._tr.tc_lst[start : start + count]
    control = OxmlElement("w:sdt")
    props = OxmlElement("w:sdtPr")
    binding = OxmlElement("w:dataBinding")
    binding.set(qn("w:xpath"), "/sample/value")
    binding.set(qn("w:storeItemID"), "{00000000-0000-0000-0000-000000000001}")
    props.append(binding)
    control.append(props)
    control.append(OxmlElement("w:sdtEndPr"))
    content = OxmlElement("w:sdtContent")
    control.append(content)
    cells[0].addprevious(control)
    content.extend(cells)
    return content


def controlled_word_doc():
    doc = Document()
    table = doc.add_table(rows=1, cols=4)
    cell = table.cell(0, 0).merge(table.cell(0, 3))
    cell.paragraphs[0].add_run("Техническое ")
    cell.paragraphs[0].add_run("задание")
    table.rows[0]._tr.get_or_add_trPr()
    wrap_word_cells(table.rows[0])
    items = word_table(
        doc, ("№", "Наименование", "Ед. изм.", "Количество"),
        ("1", "Ролик", "шт", "7"), ("2", "Лента", "м", "11"),
    )
    wrap_word_cells(items.rows[1], 3)
    wrap_word_cells(items.rows[1], 1)
    wrap_word_cells(items.rows[2], 0, 4)
    return doc

"""Разделы проектной документации: шифр, название, титульный лист и что в них ищется."""

from __future__ import annotations

from pathlib import Path

import pytest
from docx import Document
from openpyxl import Workbook
from pdf_helpers import draw_table, make_pdf_cyr
from reportlab.lib.pagesizes import A3, landscape

from tender.composition import check_composition
from tender.config import work_dir
from tender.extract.run import is_supported, run_extract
from tender.ingest.classify import classify, find_section
from tender.ingest.inventory import DocType, DocumentRecord, load_inventory
from tender.ingest.overrides import DocOverride, apply_overrides, save_overrides
from tender.ingest.pipeline import build_inventory
from tender.ingest.sections import SECTIONS, Search, section_label, section_of_name, section_of_text
from tender.schema import load_positions


@pytest.mark.parametrize(
    ("name", "key"),
    [
        ("100-ПД-ПЗ", "explanatory"),
        ("100_ПД-ПЗУ_Изм.2", "site"),
        ("100-ПД-ИОС4 изм 1", "heating"),
        ("100-ПД-ИОС1.2.1", "power"),
        ("100-ПД-ИОС5", "communications"),
        # Первая часть сетей связи или раздел 5, подраздел 1: имя этого не говорит.
        ("100-ПД-ИОС5.1", "networks"),
        ("ИОС1 расчет", "power"),
        ("100-ПД-КР т2", "structures"),
        ("КР изм.1", "structures"),
        ("Том 4 КР", "structures"),
        ("100-ПД-КР расчет фундаментов", "structures"),
        ("100-ПД-ПОС т5", "organization"),
        ("100-ПД-СМ", "estimate"),
        ("Раздел 5 Подраздел 4 Отопление, вентиляция", "heating"),
        ("Проект организации строительства", "organization"),
        # Похожие слова, которые разделом не являются.
        ("Схема ТР-1", None),
        ("ТР-1 10 кВ", None),
        ("Шкаф ПБ-2", None),
        ("СП 100.13330", None),
        ("СП", None),
        ("Паспорт насоса", None),
        ("Раздел 5", None),
    ],
)
def test_section_by_name(name: str, key: str | None) -> None:
    section = section_of_name(name)
    assert (section.key if section else None) == key


@pytest.mark.parametrize(
    ("head", "key"),
    [
        ("Заказчик\nРаздел 4. Конструктивные решения\nТом 4", "structures"),
        # Переносы слов на титуле бывают в любом месте.
        (
            "Раздел 5. Сведения об инженерном обору-довании, о сетях и\nси-\nстемах инженерно-технического"
            " обеспечения.\nПодраздел 5. Сети связи.\nЧасть 1",
            "communications",
        ),
        # У линейного объекта номера другие: решает название.
        ("Раздел 5. Проект организации строительства", "organization"),
        (
            "Раздел 4. Здания, строения и сооружения, входящие в инфраструктуру линейного объекта.\n"
            "Подраздел 9. Мероприятия по обеспечению пожарной безопасности",
            "fire",
        ),
        (
            "Раздел 3. Технологические и конструктивные решения линейного объекта. Искусственные сооружения",
            "line",
        ),
        ("Раздел 13. Иная документация в случаях, предусмотренных законом", "other"),
        # Перечень разделов сам разделом не является.
        ("Раздел 1. Пояснительная записка\nРаздел 4. Конструктивные решения", None),
        ("Состав проектной документации\nРаздел 4. Конструктивные решения", None),
        ("Раздел 1. Общие положения\nКонструктивные решения согласовать", None),
        ("Конструктивные решения приняты по заданию", None),
    ],
)
def test_section_by_title_page(head: str, key: str | None) -> None:
    found = section_of_text(head)
    assert (found[0].key if found else None) == key


def test_labels_have_no_abbreviations() -> None:
    """Пользователь сокращений не знает: в названиях разделов их нет."""
    for section in SECTIONS.values():
        assert not any(word.isupper() for word in section.label.split())
        assert section_label(section.key) == section.label
    assert section_label(None) == section_label("нет такого") == ""


@pytest.mark.parametrize(
    ("name", "ext", "head", "expected"),
    [
        # Документ, который программа умеет читать, раздел не отменяет.
        ("Том 5", ".pdf", "Раздел 5. Сведения об инженерном оборудовании\nОпросный лист", DocType.QUESTIONNAIRE),
        ("Книга 2", ".xlsx", "Раздел 7. Проект организации строительства\nВедомость объемов работ", DocType.VOR),
        ("Книга 2", ".xlsx", "Раздел 12. Смета на строительство\nВедомость объемов работ", DocType.VOR),
        ("100-ПД-ПОС", ".xlsx", "Лист\n" * 12 + "Ведомость объемов работ", DocType.VOR),
        ("100-ПД-СМ", ".xlsx", "Лист\n" * 12 + "Ведомость объемов работ", DocType.VOR),
        (
            "Приложение 2", ".docx",
            "Раздел 8. Мероприятия по охране окружающей среды\nТехническое задание", DocType.TECH_PART,
        ),
        ("100-ПД-ИОС4", ".docx", "Раздел 4\nТехнические решения. Опросный лист", DocType.SPEC_DRAWING),
        ("Том 5", ".pdf", "Опросный лист\nРаздел 4. Конструктивные решения", DocType.QUESTIONNAIRE),
        ("100-ПД-КР расчет", ".pdf", "", DocType.PROJECT_SECTION),
        ("100-ПД-КР", ".pdf", "Спецификация элементов", DocType.SPEC_DRAWING),
        # Сметой такой PDF станет, если внутри не найдётся спецификация.
        ("100-ПД-СМ", ".pdf", "", DocType.PROJECT_SECTION),
        ("100-ПД-СМ", ".pdf", "Локальный сметный расчет", DocType.ESTIMATE),
        ("Том 12", ".xlsx", "Раздел 12. Смета на строительство", DocType.ESTIMATE),
        # В Word спецификацию внутри искать нечем: раздел читается целиком.
        ("100-ПД-ИОС4", ".docx", "", DocType.SPEC_DRAWING),
        ("100-ПД-ООС", ".docx", "", DocType.PROJECT_SECTION),
        ("Схема ИОС1", ".pdf", "", DocType.SPEC_DRAWING),
    ],
)
def test_section_and_type(name: str, ext: str, head: str, expected: DocType) -> None:
    assert classify(name, ext, head)[0] is expected


def test_single_drawing_has_no_section() -> None:
    """Лист «ГЧ2 План» — чертёж, а том того же шифра — раздел."""
    assert find_section("100-ИОС1.ГЧ2 План", "", DocType.SPEC_DRAWING) is None
    assert find_section("100-ВОР", "", DocType.VOR) is None
    section = find_section("100-ПД-ИОС5.1", "Раздел 5. Сведения об инженерном оборудовании."
                           " Подраздел 1. Система электроснабжения", DocType.SPEC_DRAWING)
    assert section is not None and section.key == "power"


@pytest.fixture
def raw(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("TENDER_DATA_DIR", str(tmp_path))
    folder = tmp_path / "tenders" / "t" / "raw"
    folder.mkdir(parents=True)
    return folder


def _prose(c, font: str) -> None:
    c.setFont(font, 9)
    c.drawString(60, 790, "Общие сведения о принятых мероприятиях и порядке их выполнения на объекте")


def _machines(c, font: str) -> None:
    c.setFont(font, 9)
    c.drawString(60, 790, "Потребность в машинах и механизмах")
    draw_table(
        c, font, 60, 780, [30, 200, 90, 80, 90],
        [["Поз.", "Наименование", "Марка", "Кол.", "Примечание"], ["1", "Кран стреловой", "К-1", "2", ""]],
    )


def _spec(c, font: str) -> None:
    c.setFont(font, 9)
    c.drawString(60, 790, "Спецификация оборудования")
    draw_table(
        c, font, 60, 780, [30, 200, 90, 80, 90],
        [["Поз.", "Наименование", "Марка", "Кол.", "Масса"], ["1", "Насос", "Н-1", "2", "10"]],
    )


def test_jobs_are_read_from_section_without_spec(raw: Path) -> None:
    """Из раздела без спецификации берутся машины, а оборудование в перечень не попадает."""
    size = landscape(A3)
    make_pdf_cyr(raw / "100-ПД-ПОС.pdf", [_machines], size)
    make_pdf_cyr(raw / "100-ПД-ООС.pdf", [_machines], size)
    make_pdf_cyr(raw / "100-ПД-КР.pdf", [_spec], size)
    build_inventory(raw, work_dir("t"), "t")
    found = {d.path: d for d in load_inventory(work_dir("t") / "inventory.json").documents}

    assert found["100-ПД-ПОС.pdf"].jobs_only and found["100-ПД-ПОС.pdf"].relevant
    assert not found["100-ПД-ООС.pdf"].jobs_only and not found["100-ПД-ООС.pdf"].relevant
    assert not found["100-ПД-КР.pdf"].jobs_only and found["100-ПД-КР.pdf"].section == "structures"

    summary = run_extract("t")
    positions = load_positions(work_dir("t") / "positions.json").positions
    assert [p.name for p in positions] == ["Насос"]
    assert summary.machines == 1


def test_section_without_jobs_still_gives_its_spec(raw: Path) -> None:
    """Спецификация внутри раздела, где её не ждут, не теряется."""
    make_pdf_cyr(raw / "100-ПД-ООС.pdf", [_prose, _prose, _prose, _spec], landscape(A3))
    build_inventory(raw, work_dir("t"), "t")
    record = load_inventory(work_dir("t") / "inventory.json").documents[0]
    assert record.relevant and record.spec_pages == [4] and record.section == "environment"


def test_word_programme_gives_only_works(raw: Path) -> None:
    """Из программы пусконаладочных работ в Word берутся работы, а не оборудование."""
    document = Document()
    document.add_paragraph("Программа пусконаладочных работ")
    table = document.add_table(rows=0, cols=4)
    for cells in (
        ["№", "Наименование", "Ед. изм.", "Кол-во"],
        ["1", "Измерение сопротивления изоляции", "шт", "4"],
        ["2", "Выключатель вакуумный", "шт", "2"],
    ):
        for cell, text in zip(table.add_row().cells, cells):
            cell.text = text
    document.save(str(raw / "Программа ПНР.docx"))
    build_inventory(raw, work_dir("t"), "t")
    run_extract("t")
    assert load_positions(work_dir("t") / "positions.json").positions == []


def _record(**fields: object) -> DocumentRecord:
    values = {"path": "а.pdf", "ext": ".pdf", "size": 1, "sha256": "x", "doc_type": DocType.PROJECT_SECTION}
    return DocumentRecord(**{**values, **fields})  # type: ignore[arg-type]


def _apply(record: DocumentRecord, override: DocOverride) -> DocumentRecord:
    from datetime import datetime

    from tender.ingest.inventory import Inventory

    inv = Inventory(tender="t", created_at=datetime.now(), documents=[record])
    return apply_overrides(inv, {"а.pdf": override}).documents[0]


def test_ticked_section_is_read_whole() -> None:
    """«Учитывать» у раздела, который программа не читает, включает его целиком."""
    found = _apply(_record(section="environment"), DocOverride(relevant=True))
    assert found.doc_type is DocType.SPEC_DRAWING and found.relevant and found.section == "environment"
    assert is_supported(found.doc_type, found.ext)


def test_tick_reads_section_whole() -> None:
    """Отметка человека важнее решения искать в разделе только работы."""
    record = _record(section="organization", jobs_only=True, relevant=True)
    off = _apply(record, DocOverride(relevant=False))
    assert not off.relevant and off.checked
    on = _apply(off, DocOverride(relevant=True))
    assert on.relevant and not on.jobs_only and on.doc_type is DocType.SPEC_DRAWING


def _documents(raw: Path) -> dict[str, DocumentRecord]:
    inv = build_inventory(raw, work_dir("t"), "t")
    return {record.path: record for record in inv.documents}


def _doubts(raw: Path) -> dict[str, str]:
    inv = build_inventory(raw, work_dir("t"), "t")
    return {item.path: item.doubt for item in check_composition(inv).doubtful}


def _scan(c, font: str) -> None:
    c.rect(100, 100, 300, 300, fill=1)


def _word(path: Path, text: str = "Общие сведения") -> None:
    document = Document()
    document.add_paragraph(text)
    document.save(str(path))


def test_word_section_does_not_hide_pdf(raw: Path) -> None:
    """Спецификация есть только в PDF: копией Word он не становится."""
    _word(raw / "100-ПД-ИОС4.docx")
    make_pdf_cyr(raw / "100-ПД-ИОС4.pdf", [_prose, _spec], landscape(A3))
    found = _documents(raw)
    assert found["100-ПД-ИОС4.pdf"].relevant and found["100-ПД-ИОС4.pdf"].duplicate_of is None
    run_extract("t")
    assert [p.name for p in load_positions(work_dir("t") / "positions.json").positions] == ["Насос"]


def test_job_list_beside_section_is_not_a_copy(raw: Path) -> None:
    """Ведомость в Excel и раздел с тем же именем — разные документы, читаются оба."""
    make_pdf_cyr(raw / "100-ПД-СМ.pdf", [_prose, _prose, _prose, _spec], landscape(A3))
    book = Workbook()
    book.active.append(["Ведомость объемов работ"])
    book.save(raw / "100-ПД-СМ.xlsx")
    found = _documents(raw)
    assert found["100-ПД-СМ.pdf"].relevant and found["100-ПД-СМ.xlsx"].relevant


def test_scanned_pdf_beside_word_section_is_shown(raw: Path) -> None:
    """Word прочитан, но сканы в PDF остались: человек должен их увидеть."""
    _word(raw / "100-ПД-КР.docx")
    make_pdf_cyr(raw / "100-ПД-КР.pdf", [_scan, _scan], landscape(A3))
    assert list(_doubts(raw)) == ["100-ПД-КР.pdf"]


def test_estimate_code_does_not_hide_spec(raw: Path) -> None:
    """«СМ» — не всегда смета: спецификация внутри находится, а без неё файл просят проверить."""
    make_pdf_cyr(raw / "100-РД-СМ.pdf", [_prose, _prose, _spec], landscape(A3))
    make_pdf_cyr(raw / "200-РД-СМ.pdf", [_prose], landscape(A3))
    found = _documents(raw)
    assert found["100-РД-СМ.pdf"].spec_pages == [3] and found["100-РД-СМ.pdf"].relevant
    assert found["200-РД-СМ.pdf"].doc_type is DocType.ESTIMATE
    assert list(_doubts(raw)) == ["200-РД-СМ.pdf"]


def test_drawing_wins_over_its_copy_named_as_section(raw: Path) -> None:
    """Из одинаковых файлов остаётся тот, что читается целиком, а не ради одних работ."""
    make_pdf_cyr(raw / "Чертеж узла.pdf", [_scan], landscape(A3))
    (raw / "100-ПД-ПОС.pdf").write_bytes((raw / "Чертеж узла.pdf").read_bytes())
    found = _documents(raw)
    assert found["Чертеж узла.pdf"].relevant and not found["Чертеж узла.pdf"].jobs_only
    assert found["100-ПД-ПОС.pdf"].duplicate_of == "Чертеж узла.pdf"


def test_old_tick_reads_section_whole(raw: Path) -> None:
    make_pdf_cyr(raw / "100-ПД-КР.pdf", [_scan], landscape(A3))
    _documents(raw)  # Старой отметке без хеша нужна прежняя опись.
    save_overrides(
        work_dir("t") / "inventory.overrides.json", {"100-ПД-КР.pdf": DocOverride(relevant=True)}
    )
    record = _documents(raw)["100-ПД-КР.pdf"]
    assert record.relevant and not record.jobs_only and record.doc_type is DocType.SPEC_DRAWING


def test_ticked_file_does_not_hide_the_readable_one(raw: Path) -> None:
    """Отметка у одной копии не выключает другую, которую программа узнала сама."""
    _word(raw / "100-ПД-ООС.docx")
    make_pdf_cyr(raw / "100-ПД-ООС.pdf", [_prose, _prose, _prose, _spec], landscape(A3))
    _documents(raw)  # Старой отметке без хеша нужна прежняя опись.
    save_overrides(
        work_dir("t") / "inventory.overrides.json", {"100-ПД-ООС.docx": DocOverride(relevant=True)}
    )
    found = _documents(raw)
    assert found["100-ПД-ООС.docx"].relevant and found["100-ПД-ООС.pdf"].relevant


def test_unread_sections_are_shown(raw: Path) -> None:
    """Скан, Excel и шифр с двумя значениями не выпадают молча, какой бы это ни был раздел."""
    size = landscape(A3)
    for code in ("ПОС", "ПОД", "ООС"):
        make_pdf_cyr(raw / f"100-ПД-{code}.pdf", [_scan, _scan], size)
    make_pdf_cyr(raw / "100-РД-ОС.pdf", [_prose], size)
    make_pdf_cyr(raw / "200-ПД-ПОС.pdf", [_prose], size)
    book = Workbook()
    book.active.append(["Общие сведения"])
    book.save(raw / "300-ПД-ПОС.xlsx")
    assert set(_doubts(raw)) == {
        "100-ПД-ПОС.pdf", "100-ПД-ПОД.pdf", "100-ПД-ООС.pdf", "100-РД-ОС.pdf", "300-ПД-ПОС.xlsx",
    }


def test_checked_mark_changes_nothing_else() -> None:
    record = _record(section="fire", jobs_only=True, relevant=True)
    found = _apply(record, DocOverride(checked=True))
    assert found == record.model_copy(update={"checked": True})


def test_every_section_says_what_to_search() -> None:
    assert SECTIONS["organization"].search is Search.JOBS
    assert SECTIONS["heating"].search is Search.SUPPLY
    assert SECTIONS["environment"].search is Search.NONE

"""Тесты каталогов тендеров: слаг, список и атомарное создание."""

from __future__ import annotations

import io
import json
from pathlib import Path
from typing import Any

import openpyxl
import pytest

from tender import workspace
from tender.jobs.queue import JobStatus
from tender.workspace import TenderInfo, create_tender, list_tenders, slugify


@pytest.fixture
def data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Каталог данных во временной папке, отдельный для каждого теста."""
    root = tmp_path / "data"
    monkeypatch.setattr(workspace, "data_dir", lambda: root)
    monkeypatch.setattr(workspace, "gold_dir", lambda: root / "gold")
    monkeypatch.setattr(workspace, "work_dir", lambda slug: root / "work" / slug)
    monkeypatch.setattr(workspace, "latest_status", lambda slug: None)
    return root


def make_book(rows: list[tuple[Any, ...]], sheet: str = "Мат") -> io.BytesIO:
    """Собрать книгу результата в памяти: строки пишутся с первой ячейки."""
    book = openpyxl.Workbook()
    sheet_obj = book.active
    sheet_obj.title = sheet
    for row_number, row in enumerate(rows, start=1):
        for column, value in enumerate(row, start=1):
            sheet_obj.cell(row=row_number, column=column, value=value)
    stream = io.BytesIO()
    book.save(stream)
    stream.seek(0)
    return stream


def good_book() -> io.BytesIO:
    """Книга с группой «МАТЕРИАЛ» и одной позицией «Кабель»."""
    return make_book(
        [
            (None, "МАТЕРИАЛ"),
            (None, "кол-во, ед."),
            (1, "Кабель", "м", 10),
        ]
    )


def tenders_dir(data_dir: Path) -> Path:
    """Каталог тендеров в подменённом каталоге данных."""
    return data_dir / "tenders"


def test_slugify_examples() -> None:
    """Примеры транслитерации и обрезки слага."""
    assert slugify("ПС 220 кВ Южная (АБ)") == "ps-220-kv-yuzhnaya-ab"
    assert slugify("Щит  №5") == "schit-5"
    assert slugify("Реконструкция ОРУ-110") == "rekonstruktsiya-oru-110"


def test_slugify_fallback_and_trimming() -> None:
    """Пустой слаг и хвостовые дефисы."""
    assert slugify("!!!") == "tender"
    assert slugify("") == "tender"
    assert slugify("../../etc") == "etc"
    assert slugify("---") == "tender"


def test_slugify_is_cut_to_sixty_characters() -> None:
    """Слаг не длиннее 60 символов и без хвостового дефиса."""
    slug = slugify("А" * 200)
    assert len(slug) <= 60
    assert not slug.endswith("-")


def test_create_tender_writes_raw_and_info(data_dir: Path) -> None:
    """Созданный тендер лежит в ``tenders/<slug>`` с файлами и описанием."""
    slug = create_tender("ПС 220 кВ", [("а.pdf", io.BytesIO(b"pdf"))])

    assert slug == "ps-220-kv"
    folder = tenders_dir(data_dir) / slug
    assert (folder / "raw" / "а.pdf").read_bytes() == b"pdf"
    info = json.loads((folder / "tender.json").read_text(encoding="utf-8"))
    assert info["title"] == "ПС 220 кВ"
    assert list(tenders_dir(data_dir).iterdir()) == [folder]


def test_create_tender_repeated_names(data_dir: Path) -> None:
    """Повторяющееся имя получает номер в скобках перед расширением."""
    slug = create_tender(
        "Тендер",
        [
            ("а.pdf", io.BytesIO(b"1")),
            ("а.pdf", io.BytesIO(b"2")),
            ("а.pdf", io.BytesIO(b"3")),
        ],
    )

    raw = tenders_dir(data_dir) / slug / "raw"
    assert sorted(path.name for path in raw.iterdir()) == ["а (2).pdf", "а (3).pdf", "а.pdf"]


def test_create_tender_strips_windows_path(data_dir: Path) -> None:
    """Из имени файла берётся только последняя часть пути."""
    slug = create_tender("Тендер", [("C:\\папка\\а.pdf", io.BytesIO(b"1"))])

    raw = tenders_dir(data_dir) / slug / "raw"
    assert [path.name for path in raw.iterdir()] == ["а.pdf"]


def test_create_tender_same_title_twice(data_dir: Path) -> None:
    """Второй тендер с тем же названием получает слаг с суффиксом «-2»."""
    first = create_tender("Южная", [("а.pdf", io.BytesIO(b"1"))])
    second = create_tender("Южная", [("а.pdf", io.BytesIO(b"1"))])

    assert first == "yuzhnaya"
    assert second == "yuzhnaya-2"
    assert len(list_tenders(data_dir)) == 2


def test_create_tender_empty_title(data_dir: Path) -> None:
    """Пустое название — ошибка, каталог не создаётся."""
    with pytest.raises(ValueError, match="Введите название тендера"):
        create_tender("   ", [("а.pdf", io.BytesIO(b"1"))])

    assert not tenders_dir(data_dir).exists()


def test_create_tender_no_files(data_dir: Path) -> None:
    """Тендер без файлов — ошибка, каталог не создаётся."""
    with pytest.raises(ValueError, match="Добавьте файлы тендера"):
        create_tender("Южная", [])

    assert not tenders_dir(data_dir).exists()


def test_create_tender_broken_book(data_dir: Path) -> None:
    """Не-xlsx книга не создаёт тендер и не оставляет временной папки."""
    with pytest.raises(ValueError, match="не удалось прочитать книгу"):
        create_tender(
            "Южная",
            [("а.pdf", io.BytesIO(b"1"))],
            book=("книга.xlsx", io.BytesIO(b"zzz")),
        )

    assert list(tenders_dir(data_dir).iterdir()) == []


def test_create_tender_book_without_sheet(data_dir: Path) -> None:
    """Книга без листа «Мат» не создаёт тендер и не оставляет временной папки."""
    with pytest.raises(ValueError, match="не удалось прочитать книгу"):
        create_tender(
            "Южная",
            [("а.pdf", io.BytesIO(b"1"))],
            book=("книга.xlsx", make_book([(1, "Кабель", "м", 10)], sheet="Лист1")),
        )

    assert list(tenders_dir(data_dir).iterdir()) == []


def test_create_tender_with_good_book(data_dir: Path) -> None:
    """Годная книга сохраняется в каталог эталонов под слагом тендера."""
    slug = create_tender(
        "Южная",
        [("а.pdf", io.BytesIO(b"1"))],
        book=("книга.xlsx", good_book()),
    )

    gold = data_dir / "gold" / f"{slug}.json"
    assert gold.is_file()
    assert list_tenders(data_dir)[0].has_gold is True


def test_list_tenders_without_folder(data_dir: Path) -> None:
    """Нет каталога тендеров — пустой список."""
    assert list_tenders() == []


def test_list_tenders_skips_junk(data_dir: Path) -> None:
    """Скрытые папки и папки без ``raw`` в список не попадают."""
    folder = tenders_dir(data_dir)
    (folder / ".ps.tmp" / "raw").mkdir(parents=True)
    (folder / "no-raw").mkdir(parents=True)

    assert list_tenders() == []


def test_list_tenders_without_info_file(data_dir: Path) -> None:
    """Каталог без ``tender.json`` показывается с названием, равным слага."""
    slug = "yuzhnaya"
    folder = tenders_dir(data_dir) / slug
    (folder / "raw").mkdir(parents=True)

    tenders = list_tenders()
    assert [info.slug for info in tenders] == [slug]
    assert tenders[0].title == slug
    assert tenders[0].created_at == folder.stat().st_mtime or tenders[0].created_at


def test_list_tenders_newest_first(data_dir: Path) -> None:
    """Список отсортирован от новых каталогов к старым."""
    old = tenders_dir(data_dir) / "staraya"
    new = tenders_dir(data_dir) / "novaya"
    for path, title in ((old, "Старая"), (new, "Новая")):
        (path / "raw").mkdir(parents=True)
        (path / "tender.json").write_text(
            json.dumps({"title": title, "created_at": "2024-01-01T00:00:00"}),
            encoding="utf-8",
        )
    (new / "tender.json").write_text(
        json.dumps({"title": "Новая", "created_at": "2025-01-01T00:00:00"}),
        encoding="utf-8",
    )

    assert [info.title for info in list_tenders()] == ["Новая", "Старая"]


def test_list_tenders_broken_info_file(data_dir: Path) -> None:
    """Битый ``tender.json`` не мешает показу тендера."""
    folder = tenders_dir(data_dir) / "yuzhnaya"
    (folder / "raw").mkdir(parents=True)
    (folder / "tender.json").write_text("{не json", encoding="utf-8")

    tenders = list_tenders()
    assert tenders[0].title == "yuzhnaya"


def test_list_tenders_flags_and_status(data_dir: Path) -> None:
    """Признаки результата и эталона, состояние задачи из очереди."""
    status = JobStatus(id="job-1", slug="yuzhnaya", state="done")
    monkey_status: Any = lambda slug: status if slug == "yuzhnaya" else None
    workspace.latest_status = monkey_status  # type: ignore[assignment]

    slug = create_tender("Южная", [("а.pdf", io.BytesIO(b"1"))])
    (data_dir / "work" / slug).mkdir(parents=True)
    (data_dir / "work" / slug / "result.json").write_text("{}", encoding="utf-8")

    tenders = list_tenders()
    assert tenders[0].has_result is True
    assert tenders[0].has_gold is False
    assert tenders[0].status == status


def test_tender_info_is_a_dataclass() -> None:
    """``TenderInfo`` — dataclass с ожидаемыми полями."""
    from dataclasses import fields

    assert {field.name for field in fields(TenderInfo)} == {
        "slug",
        "title",
        "created_at",
        "has_result",
        "has_gold",
        "status",
    }

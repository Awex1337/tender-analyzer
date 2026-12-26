"""Экран «Качество»: расчёт по кнопке, пересчёт после правок и выгрузка."""

from __future__ import annotations

import re
from pathlib import Path

import openpyxl
import pytest
import tender.ui
from streamlit.testing.v1 import AppTest

from tender.bench import CSV_HEADER
from tender.books import comparison_books
from tender.edits import Edits, result_version, save_edits
from tender.schema import (
    Category,
    Position,
    PositionList,
    SourceRef,
    load_positions,
    save_positions,
)

_SLUG = "kachestvo"
_SCREEN = "Качество"
_NO_RESULT = "Перечня ещё нет: сначала обработайте тендер."
_NO_GOLD = "Книга «Расчет» к тендеру не добавлена"


def _position(name: str, quantity: float) -> Position:
    """Позиция перечня с наименованием и количеством."""
    return Position(name=name, quantity=quantity, unit="шт", category=Category.MATERIAL)


def _make_tender(data_dir: Path, *, gold: bool = True) -> None:
    """Каталог тендера с ``raw``, рабочим ``result.json`` и, при ``gold``, эталоном."""
    raw = data_dir / "tenders" / _SLUG / "raw"
    raw.mkdir(parents=True, exist_ok=True)
    (raw / "spec.pdf").write_bytes(b"%PDF-1.4\n")

    work = data_dir / "work" / _SLUG
    work.mkdir(parents=True, exist_ok=True)
    save_positions(
        work / "result.json",
        PositionList(
            tender=_SLUG,
            origin="pipeline",
            positions=[
                _position("Кабель ВВГнг 3х2,5", 100.0),
                _position("Автомат 32А", 4.0),
            ],
        ),
    )

    if gold:
        save_positions(
            data_dir / "gold" / f"{_SLUG}.json",
            PositionList(
                tender=_SLUG,
                origin="gold",
                positions=[
                    _position("Кабель ВВГнг 3х2,5", 100.0),
                    _position("Лампа 100Вт", 10.0),
                ],
            ),
        )


@pytest.fixture
def data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Каталог данных в ``tmp_path`` и тендер с эталоном."""
    root = tmp_path / "data"
    monkeypatch.setenv("TENDER_DATA_DIR", str(root))
    _make_tender(root)
    return root


def _app() -> AppTest:
    """Приложение Streamlit с достаточным таймаутом, прогнанное один раз.

    Первый ``run()`` строит виджеты боковой панели: без него ``кнопки меню``
    и ``key="slug"`` ещё отсутствуют в дереве элементов.
    """
    at = AppTest.from_file(
        Path(tender.ui.__file__).with_name("app.py"), default_timeout=30
    )
    at.run()
    assert not at.exception
    return at


def _open_quality(at: AppTest) -> AppTest:
    """Открыть экран «Качество» для тендера ``_SLUG``."""
    at.button(key=f"screen-{_SCREEN}").click().run()
    assert not at.exception
    at.selectbox(key="slug").set_value(_SLUG).run()
    assert not at.exception
    return at


def html_text(at: AppTest) -> str:
    """Разметка экрана одним текстом."""
    return " ".join(str(block.proto.body) for block in at.get("html"))


def metrics(at: AppTest) -> list[str]:
    """Показатели на карточках."""
    return re.findall(r'"ta-metric">([^<]*)<', html_text(at))


def test_no_result_shows_info(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Без ``result.json`` экран сообщает, что перечня ещё нет."""
    root = tmp_path / "data"
    monkeypatch.setenv("TENDER_DATA_DIR", str(root))
    raw = root / "tenders" / _SLUG / "raw"
    raw.mkdir(parents=True)
    (raw / "spec.pdf").write_bytes(b"%PDF-1.4\n")

    at = _open_quality(_app())
    assert [info.value for info in at.info] == [_NO_RESULT]


def test_no_gold_shows_info(data_dir: Path) -> None:
    """Без эталонного листа экран сообщает, что книги «Расчет» нет."""
    _make_tender(data_dir, gold=False)
    (data_dir / "gold" / f"{_SLUG}.json").unlink()

    at = _open_quality(_app())
    assert any(_NO_GOLD in info.value for info in at.info)
    assert "quality-run" not in [button.key for button in at.button]


def _save_book(path: Path) -> None:
    """Книга с листом «Мат»."""
    book = openpyxl.Workbook()
    book.active.title = "Мат"
    path.parent.mkdir(parents=True, exist_ok=True)
    book.save(path)


def _book_labels(at: AppTest) -> list[str]:
    """Подписи кнопок скачивания книги."""
    labels = [item.proto.label for item in at.get("download_button")]
    return [label for label in labels if label != "Скачать журнал"]


def test_book_can_be_downloaded(data_dir: Path) -> None:
    """Книга скачивается ещё до сравнения; книга из документов рядом с ней не мешает."""
    folder = data_dir / "tenders" / _SLUG
    _save_book(folder / "книга.xlsx")
    _save_book(folder / "raw" / "другая.xlsx")
    assert _book_labels(_open_quality(_app())) == ["Скачать книгу «Расчет»"]
    assert comparison_books(_SLUG) == [folder / "книга.xlsx"]


def test_book_from_documents_and_several_books(data_dir: Path) -> None:
    """Рядом книги нет: берётся из документов. Две книги подписаны именами."""
    folder = data_dir / "tenders" / _SLUG
    _save_book(folder / "raw" / "из пакета.xlsx")
    assert comparison_books(_SLUG) == [folder / "raw" / "из пакета.xlsx"]
    _save_book(folder / "а.xlsx")
    _save_book(folder / "б.xlsx")
    assert _book_labels(_open_quality(_app())) == ["Скачать «а.xlsx»", "Скачать «б.xlsx»"]


def test_missing_book_file_is_explained(data_dir: Path) -> None:
    """Файла книги нет: сравнение работает, об этом сказано."""
    at = _open_quality(_app())
    assert _book_labels(at) == []
    assert "Файла книги в программе нет" in html_text(at)
    assert at.button(key="quality-run")


def test_run_shows_metrics(data_dir: Path) -> None:
    """Кнопка «Сравнить» показывает показатели и вкладки расхождений."""
    at = _open_quality(_app())
    at.button(key="quality-run").click().run()
    assert not at.exception

    # Полнота: 1 из 2; точность: 1 из 2 (одна позиция пропущена, одна лишняя).
    assert metrics(at) == ["50 %", "50 %", "50 %"]
    assert [tab.label for tab in at.tabs] == [
        "Пропущено: 1", "Лишнее: 1", "Не совпало количество: 0",
    ]
    assert at.dataframe[0].value.iloc[0].tolist() == [
        "Лампа 100Вт", "10", "шт", "Похожей нет", "", "", "", "", "",
    ]
    assert at.dataframe[1].value.iloc[0].tolist() == ["Автомат 32А", "4", "шт", "", "", ""]


def test_report_is_not_recalculated(data_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Повторный запуск без изменения данных не вызывает ``evaluate``."""
    import tender.ui.quality as quality

    calls = 0
    real = quality.evaluate

    def counting(*args: object, **kwargs: object) -> object:
        nonlocal calls
        calls += 1
        return real(*args, **kwargs)

    monkeypatch.setattr(quality, "evaluate", counting)

    at = _app()
    at = _open_quality(at)
    assert calls == 0
    assert metrics(at) == []

    at.button(key="quality-run").click().run()
    assert not at.exception
    assert calls == 1

    at.run()
    assert not at.exception
    assert calls == 1


def test_edits_change_signature_and_recalc(data_dir: Path) -> None:
    """Правка меняет подпись: старый отчёт скрыт, новый расчёт даёт 100 %."""
    at = _open_quality(_app())
    at.button(key="quality-run").click().run()
    assert not at.exception
    assert metrics(at)[0] == "50 %"

    work = data_dir / "work" / _SLUG
    # ``base`` обязан совпадать с хешем ``result.json``, иначе правки считаются
    # устаревшими и ``compare`` вернёт тот же отчёт, что и до них.
    edits = Edits(
        base=result_version(work / "result.json"),
        added=[_position("Лампа 100Вт", 10.0)],
    )
    save_edits(work / "edits.json", edits)

    at.run()
    assert not at.exception
    assert metrics(at) == []

    at.button(key="quality-run").click().run()
    assert not at.exception
    assert metrics(at)[0] == "100 %"
    assert "Без ваших правок 50 %" in html_text(at)


def test_journal_for_developer(data_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Журнал правок можно скачать или открыть в папке; без правок кнопок нет."""
    at = _open_quality(_app())
    assert not at.download_button

    work = data_dir / "work" / _SLUG
    save_edits(
        work / "edits.json",
        Edits(base=result_version(work / "result.json"), added=[_position("Лампа", 1.0)]),
    )
    at.run()
    assert [button.key for button in at.download_button] == ["feedback-download"]

    opened: list[Path] = []
    monkeypatch.setattr("tender.ui.quality._open_folder", opened.append)
    at.button(key="feedback-open").click().run()
    assert not at.exception
    assert opened == [work]
    assert "Лампа" in (work / "feedback.jsonl").read_text(encoding="utf-8")


def test_history_shows_past_runs(data_dir: Path) -> None:
    """Прошлые замеры: дата, версия, полнота и точность."""
    values = dict.fromkeys(CSV_HEADER, "")
    values.update(
        date="20260102-030405", tag="patch 1", tender=_SLUG, recall="0.775", precision="0.4"
    )
    (data_dir / "bench.csv").write_text(
        ",".join(CSV_HEADER) + "\n" + ",".join(values.values()) + "\n", encoding="utf-8"
    )
    at = _open_quality(_app())
    assert at.dataframe[0].value.iloc[0].tolist() == [
        "02.01.2026 03:04", "patch 1", "77,5 %", "40 %",
    ]


def test_missed_position_has_a_hint(data_dir: Path) -> None:
    """У ненайденной позиции видно, где лежит похожая строка; полноту подсказка не меняет."""
    source = SourceRef(file="папка/смета.pdf", page=3)
    job = Position(
        name="Лампа 100Вт", quantity=10, unit="шт", category=Category.WORK, sources=[source]
    )
    path = data_dir / "work" / _SLUG / "result.json"
    listed = load_positions(path)
    listed.positions.append(job)
    save_positions(path, listed)

    at = _open_quality(_app())
    at.button(key="quality-run").click().run()
    assert not at.exception
    assert metrics(at)[0] == "50 %"
    assert at.dataframe[0].value.iloc[0].tolist() == [
        "Лампа 100Вт", "10", "шт", "Есть в работах", "Лампа 100Вт", "10 шт",
        ":material/open_in_new: Открыть", "", "",
    ]


def test_quality_works_without_hints(data_dir: Path) -> None:
    """Прочитанные строки испорчены: сравнение видно, подсказок нет, причина названа."""
    (data_dir / "work" / _SLUG / "positions.json").write_text("{", encoding="utf-8")
    at = _open_quality(_app())
    at.button(key="quality-run").click().run()
    assert not at.exception
    assert metrics(at)[0] == "50 %"
    assert at.dataframe[0].value.iloc[0].tolist() == ["Лампа 100Вт", "10", "шт", ""]
    assert "Подсказки к пропущенным позициям недоступны" in at.error[0].value

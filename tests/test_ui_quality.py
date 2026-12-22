"""Экран «Качество»: расчёт по кнопке, пересчёт после правок и выгрузка."""

from __future__ import annotations

from pathlib import Path

import pytest
import tender.ui
from streamlit.testing.v1 import AppTest

from tender.edits import Edits, RowEdit, save_edits
from tender.schema import Category, Position, PositionList, load_positions, save_positions

_SLUG = "kachestvo"
_SCREEN = "Качество"
_NO_RESULT = "Перечня ещё нет: сначала обработайте тендер."
_NO_GOLD = "Эталона нет: книга «Расчет» к тендеру не добавлена."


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
                _position("Лампа 100Вт", 10.0),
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
                    _position("Автомат 32А", 4.0),
                    _position("Гильза 1х16", 12.0),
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

    Первый ``run()`` строит виджеты боковой панели: без него ``key="screen"``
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
    at.radio(key="screen").set_value(_SCREEN).run()
    assert not at.exception
    at.selectbox(key="slug").set_value(_SLUG).run()
    assert not at.exception
    return at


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
    assert [info.value for info in at.info] == [_NO_GOLD]


def test_run_shows_metrics(data_dir: Path) -> None:
    """Кнопка «Рассчитать» показывает метрики и таблицы расхождений."""
    at = _open_quality(_app())
    at.button(key="quality-run").click().run()
    assert not at.exception

    values = [metric.value for metric in at.metric]
    assert values[0] == "75.0 %"
    assert values[1] == "100.0 %"
    assert any("Пропущено: 1" in str(item.value) for item in at.markdown)
    assert any("Лишнее: 0" in str(item.value) for item in at.markdown)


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
    assert at.metric == []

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
    assert at.metric[0].value == "75.0 %"

    work = data_dir / "work" / _SLUG
    positions = load_positions(work / "result.json").positions
    edits = Edits(
        base="нет",
        rows=[
            RowEdit(
                index=0,
                before=positions[0],
                after=Position(name="Другое наименование", quantity=1.0),
            )
        ],
        added=[_position("Гильза 1х16", 12.0)],
    )
    save_edits(work / "edits.json", edits)

    at.run()
    assert not at.exception
    assert at.metric == []

    at.button(key="quality-run").click().run()
    assert not at.exception
    assert at.metric[0].value == "100.0 %"
    assert at.metric[0].delta == "+25.0 п.п."


def test_feedback_export(data_dir: Path) -> None:
    """Кнопка «Выгрузить правки» пишет ``feedback.jsonl`` и показывает путь."""
    at = _open_quality(_app())
    at.button(key="feedback-export").click().run()
    assert not at.exception

    path = data_dir / "work" / _SLUG / "feedback.jsonl"
    assert path.is_file()
    assert any("Правки сохранены" in str(item.value) for item in at.success)

"""Тесты ярлыка рабочего стола: содержимое Exec и установка файла."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from tender.ui.launch import SHORTCUT_NAME, install_shortcut, shortcut_text


@pytest.fixture(autouse=True)
def clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Убрать все переменные ``TENDER_*`` из окружения теста."""
    for name in [key for key in __import__("os").environ if key.startswith("TENDER_")]:
        monkeypatch.delenv(name, raising=False)


def _exec_line(text: str) -> str:
    """Строка ``Exec=`` из текста ярлыка."""
    return next(line for line in text.splitlines() if line.startswith("Exec="))


def test_exec_without_variables() -> None:
    """Без переменных ``TENDER_*`` запускается только сама программа."""
    assert _exec_line(shortcut_text()) == f'Exec="{sys.executable}" -m tender.cli ui'


def test_exec_keeps_variables_in_order(monkeypatch: pytest.MonkeyPatch) -> None:
    """Переменные подставляются через ``env`` по алфавиту."""
    monkeypatch.setenv("TENDER_LLM_MODEL", "qwen")
    monkeypatch.setenv("TENDER_DATA_DIR", "/data")
    line = _exec_line(shortcut_text())
    assert line == (
        f'Exec=env "TENDER_DATA_DIR=/data" "TENDER_LLM_MODEL=qwen" '
        f'"{sys.executable}" -m tender.cli ui'
    )


def test_blank_variable_is_skipped(monkeypatch: pytest.MonkeyPatch) -> None:
    """Пустая переменная не попадает в ярлык."""
    monkeypatch.setenv("TENDER_DATA_DIR", "   ")
    assert _exec_line(shortcut_text()) == f'Exec="{sys.executable}" -m tender.cli ui'


def test_percent_is_doubled(monkeypatch: pytest.MonkeyPatch) -> None:
    """Символ ``%`` удваивается: в .desktop он служебный."""
    monkeypatch.setenv("TENDER_DATA_DIR", "a%b")
    assert '"TENDER_DATA_DIR=a%%b"' in _exec_line(shortcut_text())


def test_dollar_is_escaped(monkeypatch: pytest.MonkeyPatch) -> None:
    """Знак доллара пишется двумя обратными слэшами и самим долларом."""
    monkeypatch.setenv("TENDER_DATA_DIR", "a$b")
    assert '"TENDER_DATA_DIR=a\\\\$b"' in _exec_line(shortcut_text())


def test_install_shortcut_writes_file(tmp_path: Path) -> None:
    """Файл ярлыка создаётся в указанном каталоге и содержит Terminal=true."""
    path = install_shortcut(tmp_path)
    assert path == tmp_path / SHORTCUT_NAME
    assert "Terminal=true" in path.read_text(encoding="utf-8")


def test_cli_install_shortcut(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Команда ``ui --install-shortcut`` создаёт ярлык и не запускает сервер."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))

    def fail_run_ui(**kwargs: object) -> int:
        raise AssertionError("сервер не должен запускаться")

    monkeypatch.setattr("tender.ui.launch.run_ui", fail_run_ui)

    from tender.cli import main

    assert main(["ui", "--install-shortcut"]) == 0
    assert (home / ".local" / "share" / "applications" / SHORTCUT_NAME).is_file()

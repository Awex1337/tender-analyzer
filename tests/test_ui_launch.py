"""Тесты запуска приложения: команда Streamlit и остановка обоих процессов."""

from __future__ import annotations

import socket
import subprocess
from pathlib import Path
from typing import Any

import pytest

from tender.ui import launch


class FakeProcess:
    """Процесс-заглушка: запоминает вызовы остановки и завершение."""

    def __init__(self, command: list[str], finished: bool = False) -> None:
        self.command = command
        self.returncode: int | None = 0 if finished else None
        self.terminated = False
        self.killed = False
        self.waited: list[float | None] = []

    def poll(self) -> int | None:
        return self.returncode

    def wait(self, timeout: float | None = None) -> int:
        self.waited.append(timeout)
        self.returncode = 0
        return 0

    def terminate(self) -> None:
        self.terminated = True

    def kill(self) -> None:
        self.killed = True


class FakePopen:
    """Фабрика процессов: записывает команды и созданные объекты."""

    def __init__(self, finished: bool = False) -> None:
        self.commands: list[list[str]] = []
        self.processes: list[FakeProcess] = []
        self.finished = finished

    def __call__(self, command: list[str], **kwargs: Any) -> FakeProcess:
        self.commands.append(list(command))
        process = FakeProcess(list(command), finished=self.finished)
        self.processes.append(process)
        return process


def free_port() -> int:
    """Свободный порт: номер берётся у закрытого сокета."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def test_streamlit_command_is_local_and_silent() -> None:
    """Сервер слушает только 127.0.0.1 и не собирает статистику."""
    command = launch.streamlit_command(8511, headless=True)

    assert command[command.index("--server.address") + 1] == "127.0.0.1"
    assert command[command.index("--browser.gatherUsageStats") + 1] == "false"
    assert Path(command[command.index("run") + 1]).is_file()


def test_run_ui_starts_worker_first_and_stops_it_after_server() -> None:
    """Воркер запускается до сервера и останавливается после его завершения."""
    popen = FakePopen()

    code = launch.run_ui(port=8511, open_browser=False, popen=popen)

    assert code == 0
    assert popen.commands[0] == launch.worker_command()
    assert popen.commands[1][:4] == launch.streamlit_command(8511, True)[:4]
    worker, server = popen.processes
    assert worker.terminated is True
    assert worker.killed is False
    assert server.terminated is False


def test_run_ui_does_not_start_second_worker() -> None:
    """Живой воркер не запускает второй процесс."""
    popen = FakePopen()

    launch.run_ui(
        port=8511,
        open_browser=False,
        popen=popen,
    )

    assert popen.commands == [launch.streamlit_command(8511, True)]


def test_run_ui_skips_worker_when_alive(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """При ``worker_alive()`` создаётся только сервер."""
    monkeypatch.setattr(launch, "worker_alive", lambda: True)
    popen = FakePopen()

    launch.run_ui(port=8511, open_browser=False, popen=popen)

    assert popen.commands == [launch.streamlit_command(8511, True)]


def test_run_ui_rejects_busy_port() -> None:
    """Занятый чужим процессом порт — ошибка с номером порта."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as busy:
        busy.bind(("127.0.0.1", 0))
        busy.listen(1)
        port = int(busy.getsockname()[1])

        with pytest.raises(ValueError, match=str(port)):
            launch.run_ui(port=port, open_browser=False, popen=FakePopen())


def test_run_ui_opens_browser_when_already_running(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Уже запущенное приложение: печатается сообщение и открывается страница."""
    messages: list[str] = []
    opened: list[str] = []
    monkeypatch.setattr(launch, "port_busy", lambda port: True)
    monkeypatch.setattr(launch, "already_running", lambda port: True)
    monkeypatch.setattr(launch, "webbrowser", type("B", (), {"open": staticmethod(opened.append)})())
    monkeypatch.setattr("builtins.print", messages.append)

    assert launch.run_ui(port=8511, open_browser=True, popen=FakePopen()) == 0
    assert messages == ["Программа уже запущена, открываю страницу"]
    assert opened == ["http://127.0.0.1:8511"]


def test_run_ui_without_browser_does_not_open_page(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """С ``open_browser=False`` страница не открывается."""
    opened: list[str] = []
    monkeypatch.setattr(launch, "port_busy", lambda port: True)
    monkeypatch.setattr(launch, "already_running", lambda port: True)
    monkeypatch.setattr(launch, "webbrowser", type("B", (), {"open": staticmethod(opened.append)})())

    assert launch.run_ui(port=8511, open_browser=False, popen=FakePopen()) == 0
    assert opened == []


def test_finish_kills_process_that_ignores_terminate() -> None:
    """Процесс, не завершившийся после ``terminate``, убивается."""

    class Stubborn(FakeProcess):
        def wait(self, timeout: float | None = None) -> int:
            self.waited.append(timeout)
            if self.terminated and not self.killed:
                raise subprocess.TimeoutExpired("streamlit", timeout or 0)
            self.returncode = 0
            return 0

    process = Stubborn(["streamlit"])
    launch._finish(process, 0.1)

    assert process.terminated is True
    assert process.killed is True

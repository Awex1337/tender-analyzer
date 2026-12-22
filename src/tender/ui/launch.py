"""Запуск Streamlit-приложения и воркера очереди одной командой.

Сервер слушает только 127.0.0.1: с других компьютеров приложение недоступно,
статистика использования не отправляется. При остановке убиваются оба
процесса, поэтому обработчики сигналов сначала запрещают сигналы, а затем
выходят — второй сигнал не должен прервать блок ``finally``.
"""

from __future__ import annotations

import signal
import socket
import subprocess
import sys
import webbrowser
from pathlib import Path
from types import FrameType
from typing import Any

import httpx

from tender.jobs.queue import worker_alive

#: Приложение, которое запускает Streamlit.
APP_PATH = Path(__file__).with_name("app.py")

#: Порт Streamlit по умолчанию.
DEFAULT_PORT = 8501

#: Сигналы, которые перехватывает обработчик остановки.
_SIGNALS: tuple[int, ...] = (signal.SIGTERM, signal.SIGHUP, signal.SIGINT)

#: Запас времени на завершение сервера и воркера, секунды.
_SERVER_GRACE = 10.0
_WORKER_GRACE = 15.0


def streamlit_command(port: int, headless: bool) -> list[str]:
    """Команда запуска Streamlit: только локальный адрес, без статистики."""
    return [
        sys.executable,
        "-m",
        "streamlit",
        "run",
        str(APP_PATH),
        "--server.address",
        "127.0.0.1",
        "--server.port",
        str(port),
        "--server.headless",
        "true" if headless else "false",
        "--server.showEmailPrompt",
        "false",
        "--browser.gatherUsageStats",
        "false",
        "--server.maxUploadSize",
        "2048",
        "--server.fileWatcherType",
        "none",
        "--client.toolbarMode",
        "minimal",
    ]


def worker_command() -> list[str]:
    """Команда запуска воркера очереди отдельным процессом."""
    return [sys.executable, "-m", "tender.cli", "worker"]


def port_busy(port: int) -> bool:
    """Занят ли локальный порт: на нём кто-то отвечает на подключение."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(1.0)
        return sock.connect_ex(("127.0.0.1", port)) == 0


def already_running(port: int) -> bool:
    """Запущено ли приложение на порту: отвечает health-запрос и жив воркер."""
    try:
        response = httpx.get(
            f"http://127.0.0.1:{port}/_stcore/health", timeout=3, trust_env=False
        )
    except httpx.HTTPError:
        return False
    return response.status_code == 200 and worker_alive()


def _finish(process: subprocess.Popen[Any] | None, timeout: float) -> None:
    """Остановить процесс, если он ещё работает."""
    if process is None or process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()


def _stop(signum: int, frame: FrameType | None) -> None:
    """Сигнал обработчика: сначала запретить сигналы, затем выйти.

    Порядок важен: при закрытии окна терминала приходят несколько сигналов
    подряд, и второй прервал бы блок ``finally``, оставив процессы живыми.
    """
    for sig in _SIGNALS:
        signal.signal(sig, signal.SIG_IGN)
    raise SystemExit(0)


def run_ui(
    port: int = DEFAULT_PORT,
    open_browser: bool = True,
    popen: Any = subprocess.Popen,
) -> int:
    """Запустить воркер и сервер; вернуть код завершения сервера.

    Args:
        port: Локальный порт сервера.
        open_browser: Открывать ли страницу браузера.
        popen: Фабрика процессов; в тестах подменяется на записывающую заглушку.

    Returns:
        Код завершения сервера Streamlit.

    Raises:
        ValueError: Порт занят чужим процессом.
    """
    if port_busy(port):
        if already_running(port):
            print("Программа уже запущена, открываю страницу")
            if open_browser:
                webbrowser.open(f"http://127.0.0.1:{port}")
            return 0
        raise ValueError(f"порт {port} занят, укажите другой: --port")

    previous: dict[int, Any] = {}
    worker: subprocess.Popen[Any] | None = None
    server: subprocess.Popen[Any] | None = None
    try:
        for sig in _SIGNALS:
            previous[sig] = signal.signal(sig, _stop)
        if not worker_alive():
            worker = popen(worker_command())
        server = popen(streamlit_command(port, headless=not open_browser))
        return int(server.wait())
    finally:
        # Выход из finally без печати: терминал может быть уже закрыт.
        _finish(server, _SERVER_GRACE)
        _finish(worker, _WORKER_GRACE)
        for sig, handler in previous.items():
            signal.signal(sig, handler)

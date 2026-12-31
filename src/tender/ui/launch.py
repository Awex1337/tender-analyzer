"""Запуск Streamlit-приложения и воркера очереди одной командой.

Обычно сервер слушает только 127.0.0.1, и с других компьютеров приложение
недоступно. Доступ из сети включается отдельно и всегда закрыт паролем.
Статистика использования не отправляется. При остановке убиваются оба
процесса, поэтому обработчики сигналов сначала запрещают сигналы, а затем
выходят — второй сигнал не должен прервать блок ``finally``.
"""

from __future__ import annotations

import os
import re
import signal
import socket
import subprocess
import sys
import time
import webbrowser
from pathlib import Path
from threading import Thread
from types import FrameType
from typing import Any

import httpx

from tender.jobs.queue import worker_alive
from tender.ui.access import ensure_password, load_password, new_password

#: Приложение, которое запускает Streamlit.
APP_PATH = Path(__file__).with_name("app.py")

#: Оно же, закрытое паролем, для доступа с других компьютеров.
NETWORK_APP_PATH = Path(__file__).with_name("network_app.py")

#: Порт Streamlit по умолчанию.
DEFAULT_PORT = 8501

#: Оформление: тёмная тема с синими кнопками.
THEME: dict[str, str] = {
    "base": "dark",
    "primaryColor": "#2f6fde",
    "backgroundColor": "#171612",
    "secondaryBackgroundColor": "#201f1b",
    "textColor": "#f3f0e8",
    "borderColor": "#46443c",
}

#: Сигналы, которые перехватывает обработчик остановки.
_SIGNALS: tuple[int, ...] = (signal.SIGTERM, signal.SIGHUP, signal.SIGINT)

#: Запас времени на завершение сервера и воркера, секунды.
_SERVER_GRACE = 10.0
_WORKER_GRACE = 15.0

#: Сколько ждать запуска сервера, чтобы открыть страницу, секунды.
_START_WAIT = 60.0

#: Имя файла ярлыка рабочего стола.
SHORTCUT_NAME = "tender-analyzer.desktop"

#: Второй ярлык: тот же запуск, но с доступом с других компьютеров.
NETWORK_SHORTCUT_NAME = "tender-analyzer-network.desktop"

#: Префикс переменных окружения, которые ярлык переносит в команду запуска.
TENDER_ENV_PREFIX = "TENDER_"


def streamlit_command(port: int, headless: bool, network: bool = False) -> list[str]:
    """Команда запуска Streamlit без статистики.

    Обычно сервер доступен только с этого компьютера. При ``network`` он
    принимает подключения из сети, но запускается приложение с паролем.
    """
    return [
        sys.executable,
        "-m",
        "streamlit",
        "run",
        str(NETWORK_APP_PATH if network else APP_PATH),
        "--server.address",
        "0.0.0.0" if network else "127.0.0.1",
        "--browser.serverAddress",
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
        *(part for name, value in THEME.items() for part in (f"--theme.{name}", value)),
        *([] if network else ["--", "--local-folder"]),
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


def network_open(port: int) -> bool:
    """Закрыто ли работающее приложение паролем, то есть пускает ли оно из сети."""
    try:
        response = httpx.get(
            f"http://127.0.0.1:{port}/_stcore/host-config", timeout=3, trust_env=False
        )
    except httpx.HTTPError:
        return False
    return response.status_code == 401


def _quote(value: str) -> str:
    """Один аргумент команды в кавычках, пригодный для строки ``Exec=``.

    Порядок экранирования важен: сначала обратный слэш перед ``\\``, ``"``,
    ``$`` и ```` ` ````, затем удвоение всех обратных слэшей (в .desktop-файле
    слэш сам является символом экранирования), затем удвоение ``%`` и, наконец,
    кавычки.

    Args:
        value: Значение аргумента как есть.

    Returns:
        Аргумент в двойных кавычках.
    """
    escaped = re.sub(r'([\\"$`])', r'\\\1', value)
    escaped = escaped.replace("\\", "\\\\")
    escaped = escaped.replace("%", "%%")
    return f'"{escaped}"'


def _tender_env() -> list[tuple[str, str]]:
    """Непустые переменные окружения ``TENDER_*``, отсортированные по имени."""
    return sorted(
        (name, value)
        for name, value in os.environ.items()
        if name.startswith(TENDER_ENV_PREFIX) and value.strip()
    )


def shortcut_text(network: bool = False) -> str:
    """Текст ярлыка рабочего стола для запуска приложения.

    Ярлык не видит переменные из ``.bashrc``, поэтому все непустые переменные
    ``TENDER_*`` подставляются в команду через ``env``. Путь интерпретатора не
    разрешается: внутри виртуального окружения должен остаться путь окружения.

    Args:
        network: Ярлык включает доступ с других компьютеров. Его окно не
            закрывается само: в нём пароль или причина, почему доступа нет.

    Returns:
        Готовое содержимое .desktop-файла, заканчивающееся переводом строки.
    """
    command = [_quote(sys.executable), "-m", "tender.cli", "ui"]
    if network:
        command += ["--network", "--pause"]
    env = _tender_env()
    if env:
        command = ["env", *(_quote(f"{name}={value}") for name, value in env), *command]
    return (
        "[Desktop Entry]\n"
        "Type=Application\n"
        f"Name=Анализ тендеров{': доступ по паролю' if network else ''}\n"
        f"Exec={' '.join(command)}\n"
        "Terminal=true\n"
    )


def install_shortcuts(apps_dir: Path | None = None) -> list[Path]:
    """Записать оба ярлыка, обычный и с доступом по паролю; вернуть пути к ним.

    Args:
        apps_dir: Каталог ярлыков; по умолчанию ``~/.local/share/applications``.
    """
    folder = apps_dir if apps_dir is not None else Path.home() / ".local" / "share" / "applications"
    folder.mkdir(parents=True, exist_ok=True)
    paths = []
    for name, network in ((SHORTCUT_NAME, False), (NETWORK_SHORTCUT_NAME, True)):
        path = folder / name
        path.write_text(shortcut_text(network), encoding="utf-8")
        paths.append(path)
    return paths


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


def _announce(password: str, port: int) -> None:
    """Напечатать пароль и порт для настройки роутера."""
    print("Программа открыта для других компьютеров.")
    print(f"Пароль для входа: {password}")
    print(f"Порт для роутера: {port}")
    print("Чтобы закрыть доступ, закройте окно, где запущена программа.", flush=True)


def _open_when_ready(port: int) -> None:
    """Открыть страницу, как только сервер начнёт отвечать.

    Закрытое паролем приложение Streamlit запускает как сервер ASGI и
    браузер при этом сам не открывает.
    """
    deadline = time.monotonic() + _START_WAIT
    while time.monotonic() < deadline:
        if port_busy(port):
            webbrowser.open(f"http://127.0.0.1:{port}")
            return
        time.sleep(0.3)


def run_ui(
    port: int = DEFAULT_PORT,
    open_browser: bool = True,
    network: bool = False,
    change_password: bool = False,
    popen: Any = subprocess.Popen,
) -> int:
    """Запустить воркер и сервер; вернуть код завершения сервера.

    Args:
        port: Локальный порт сервера.
        open_browser: Открывать ли страницу браузера.
        network: Пускать ли с других компьютеров; вход тогда по паролю.
        change_password: Заменить пароль новым; прежние входы закроются.
        popen: Фабрика процессов; в тестах подменяется на записывающую заглушку.

    Returns:
        Код завершения сервера Streamlit.

    Raises:
        ValueError: Порт занят чужим процессом, программа уже запущена без
            доступа из сети или файл пароля испорчен.
    """
    if port_busy(port):
        running = already_running(port)
        if network and (change_password or not running or not network_open(port)):
            raise ValueError(
                f"порт {port} занят, доступ не изменён. Скорее всего, программа уже "
                "запущена. Дождитесь конца обработки, закройте её окно терминала и "
                "запустите доступ ещё раз"
            )
        if running:
            if network:
                _announce(load_password(), port)
            print("Программа уже запущена, открываю страницу")
            if open_browser:
                webbrowser.open(f"http://127.0.0.1:{port}")
            return 0
        raise ValueError(f"порт {port} занят, укажите другой: --port")

    if network:
        _announce(new_password() if change_password else ensure_password(), port)

    previous: dict[int, Any] = {}
    worker: subprocess.Popen[Any] | None = None
    server: subprocess.Popen[Any] | None = None
    try:
        for sig in _SIGNALS:
            previous[sig] = signal.signal(sig, _stop)
        if not worker_alive():
            worker = popen(worker_command())
        server = popen(streamlit_command(port, headless=not open_browser, network=network))
        if network and open_browser:
            Thread(target=_open_when_ready, args=(port,), daemon=True).start()
        return int(server.wait())
    finally:
        # Выход из finally без печати: терминал может быть уже закрыт.
        _finish(server, _SERVER_GRACE)
        _finish(worker, _WORKER_GRACE)
        for sig, handler in previous.items():
            signal.signal(sig, handler)

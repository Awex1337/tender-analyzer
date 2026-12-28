"""Доступ с других компьютеров: пароль закрывает сервер целиком."""

from __future__ import annotations

import stat
from pathlib import Path

import pytest
from starlette.applications import Starlette
from starlette.datastructures import URL
from starlette.responses import PlainTextResponse
from starlette.routing import Route, WebSocketRoute
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from tender.ui import access, launch

SITE = "https://site.example"
SOCKET = "/_stcore/stream"
SOCKET_URL = f"wss://site.example{SOCKET}"


@pytest.fixture(autouse=True)
def config_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Пароль теста лежит во временной папке, ответ на ошибку без паузы."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setattr(access, "_WRONG_DELAY", 0)
    return tmp_path


async def _secret(request) -> PlainTextResponse:
    return PlainTextResponse("секрет")


async def _socket(websocket) -> None:
    await websocket.accept()
    await websocket.send_text(websocket.headers.get("origin", "нет"))
    await websocket.close()


def make_client(password: str) -> TestClient:
    """Сервер-заглушка за паролем, открытый по чужому имени через HTTPS."""
    inner = Starlette(
        routes=[
            WebSocketRoute(SOCKET, _socket),
            Route("/{path:path}", _secret, methods=["GET", "PUT", "DELETE"]),
        ]
    )
    return TestClient(
        access.PasswordGate(inner, password), base_url=SITE, follow_redirects=False
    )


def login(client: TestClient, password: str):
    """Отправить форму входа, как это делает браузер."""
    return client.post("/login", data={"password": password}, headers={"Origin": SITE})


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/media/file.pdf"),
        ("GET", "/static/app.js"),
        ("GET", "/_stcore/host-config"),
        ("PUT", "/_stcore/upload_file/a/b"),
        ("DELETE", "/_stcore/upload_file/a/b"),
    ],
)
def test_nothing_is_served_without_login(method: str, path: str) -> None:
    """Без входа закрыты файлы, загрузка и служебные адреса."""
    response = make_client(access.new_password()).request(method, path)
    assert response.status_code == 401
    assert "секрет" not in response.text


@pytest.mark.parametrize(
    ("scope_path", "url_path", "expected"),
    [
        ("/media/file.pdf", "/_stcore/health", 401),
        ("/_stcore/health", "/media/file.pdf", 200),
    ],
)
def test_access_uses_scope_path(
    monkeypatch: pytest.MonkeyPatch, scope_path: str, url_path: str, expected: int
) -> None:
    """При расхождении путей доступ определяет тот же путь ASGI, что и маршрутизацию."""
    monkeypatch.setattr(access.Request, "url", property(lambda self: URL(SITE + url_path)))
    response = make_client(access.new_password()).get(scope_path)
    assert response.status_code == expected


def test_login_redirects_to_first_page() -> None:
    response = make_client(access.new_password()).get("/login")
    assert response.status_code == 303 and response.headers["location"] == "/"


def test_first_page_asks_password() -> None:
    """Вместо программы показана форма входа."""
    response = make_client(access.new_password()).get("/")
    assert 'type="password"' in response.text
    assert "секрет" not in response.text


def test_login_opens_everything() -> None:
    """После входа доступны страницы, файлы и websocket."""
    password = access.new_password()
    client = make_client(password)
    response = login(client, password)
    assert response.status_code == 303 and response.headers["location"] == "/"
    cookie = response.headers["set-cookie"].lower()
    assert "httponly" in cookie and "secure" in cookie and "samesite=lax" in cookie
    assert password not in cookie
    assert client.get("/").text == "секрет"
    assert client.get("/media/file.pdf").text == "секрет"
    with client.websocket_connect(SOCKET_URL, headers={"Origin": SITE}) as socket:
        assert socket.receive_text() == "нет"


def test_password_may_be_typed_loosely() -> None:
    """Дефисы, пробелы и заглавные буквы не мешают."""
    password = access.new_password()
    typed = f" {password.replace('-', ' ').upper()} "
    assert login(make_client(password), typed).status_code == 303


@pytest.mark.parametrize("given", ["", "неверный", "a" * 16])
def test_wrong_password_is_refused(given: str) -> None:
    """Неверный пароль не открывает ничего."""
    client = make_client(access.new_password())
    response = login(client, given)
    assert response.status_code == 401 and "Пароль не подошёл" in response.text
    assert "set-cookie" not in response.headers
    assert client.get("/media/file.pdf").status_code == 401


def test_huge_form_is_refused() -> None:
    """Длинный запрос на вход не читается в память."""
    assert login(make_client(access.new_password()), "a" * 5000).status_code == 413


@pytest.mark.parametrize("origin", ["https://other.example", None])
def test_socket_rejects_foreign_site(origin: str | None) -> None:
    """Чужая страница в том же браузере к программе не подключится."""
    password = access.new_password()
    client = make_client(password)
    login(client, password)
    with client.websocket_connect(SOCKET_URL, headers={"Origin": SITE}):
        pass
    headers = {"Origin": origin} if origin else {}
    with pytest.raises(WebSocketDisconnect), client.websocket_connect(SOCKET_URL, headers=headers):
        pass


def test_socket_needs_login() -> None:
    """Websocket без входа закрыт."""
    client = make_client(access.new_password())
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(SOCKET_URL, headers={"Origin": SITE}):
            pass


def test_forged_expired_and_old_tickets(monkeypatch: pytest.MonkeyPatch) -> None:
    """Поддельная, просроченная и выданная по старому паролю отметки не действуют."""
    password = access.new_password()
    client = make_client(password)
    login(client, password)
    ticket = client.cookies["tender_access"]

    def status(value: str, secret: str = password) -> int:
        return make_client(secret).get(
            "/media/a", headers={"Cookie": f"tender_access={value}"}
        ).status_code

    assert status(ticket) == 200
    until, rest = ticket.split(".", 1)
    assert status(f"{int(until) + 1}.{rest}") == 401
    assert status("a.b.c") == 401
    assert status(ticket, access.new_password()) == 401
    now = access.time.time()
    monkeypatch.setattr(access.time, "time", lambda: now + 8 * 24 * 3600)
    assert status(ticket) == 401


def test_password_is_kept_private(config_dir: Path) -> None:
    """Файл пароля читает только владелец, второй запуск берёт тот же пароль."""
    password = access.ensure_password()
    path = access.password_path()
    assert path.is_relative_to(config_dir)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert access.ensure_password() == password
    assert access.new_password() != password


@pytest.mark.parametrize("text", ["", "123"])
def test_broken_password_file_stops_launch(text: str) -> None:
    """С пустым или коротким паролем доступ не включается."""
    path = access.password_path()
    path.parent.mkdir(parents=True)
    path.write_text(text, encoding="utf-8")
    commands_run: list[object] = []
    with pytest.raises(ValueError, match="пароля"):
        launch.run_ui(
            port=8511, open_browser=False, network=True, popen=lambda c: commands_run.append(c)
        )
    assert commands_run == []


def test_network_app_needs_password() -> None:
    """Сам сервер без пароля тоже не запускается."""
    with pytest.raises(ValueError, match="не задан"):
        access.load_password()


def test_network_command_uses_protected_app() -> None:
    """Из сети доступна только программа с паролем, обычный запуск остаётся местным."""
    outside = launch.streamlit_command(8511, True, network=True)
    assert outside[outside.index("--server.address") + 1] == "0.0.0.0"
    assert outside[outside.index("run") + 1] == str(launch.NETWORK_APP_PATH)
    local = launch.streamlit_command(8511, True)
    assert local[local.index("--server.address") + 1] == "127.0.0.1"
    assert local[local.index("run") + 1] == str(launch.APP_PATH)


def test_network_launch_starts_protected_app(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Запуск с доступом из сети поднимает именно закрытую программу и называет пароль."""
    monkeypatch.setattr(launch, "worker_alive", lambda: True)
    monkeypatch.setattr(launch, "port_busy", lambda port: False)
    commands: list[list[str]] = []

    class Finished:
        def poll(self) -> int:
            return 0

        def wait(self) -> int:
            return 0

    launch.run_ui(
        port=8511,
        open_browser=False,
        network=True,
        popen=lambda command: commands.append(command) or Finished(),
    )
    assert commands == [launch.streamlit_command(8511, True, network=True)]
    assert access.load_password() in capsys.readouterr().out


def test_network_refuses_running_program(monkeypatch: pytest.MonkeyPatch) -> None:
    """Если программа уже открыта, доступ не включается молча."""
    monkeypatch.setattr(launch, "port_busy", lambda port: True)
    with pytest.raises(ValueError, match="закройте её окно"):
        launch.run_ui(port=8511, network=True)
    assert not access.password_path().exists()


@pytest.mark.parametrize(
    ("flags", "network", "change"),
    [([], False, False), (["--network"], True, False), (["--new-password"], True, True)],
)
def test_cli_flags(
    monkeypatch: pytest.MonkeyPatch, flags: list[str], network: bool, change: bool
) -> None:
    """Без ключа доступ из сети выключен."""
    from tender.cli import main

    seen: dict[str, object] = {}
    monkeypatch.setattr(launch, "run_ui", lambda **options: seen.update(options) or 0)
    assert main(["ui", *flags]) == 0
    assert (seen["network"], seen["change_password"]) == (network, change)


def test_network_launch_when_access_is_already_open(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Доступ уже открыт: повторный запуск снова показывает пароль, второго сервера нет."""
    password = access.new_password()
    monkeypatch.setattr(launch, "port_busy", lambda port: True)
    monkeypatch.setattr(launch, "already_running", lambda port: True)
    monkeypatch.setattr(launch, "network_open", lambda port: True)
    assert launch.run_ui(port=8511, open_browser=False, network=True, popen=None) == 0
    assert password in capsys.readouterr().out
    # Работающий сервер помнит прежний пароль, поэтому сменить его нельзя.
    with pytest.raises(ValueError, match="закройте её окно"):
        launch.run_ui(port=8511, network=True, change_password=True)
    assert access.load_password() == password


def test_network_launch_when_program_is_local(monkeypatch: pytest.MonkeyPatch) -> None:
    """Программа открыта обычным ярлыком: страница не открывается молча."""
    monkeypatch.setattr(launch, "port_busy", lambda port: True)
    monkeypatch.setattr(launch, "already_running", lambda port: True)
    monkeypatch.setattr(launch, "network_open", lambda port: False)
    with pytest.raises(ValueError, match="закройте её окно"):
        launch.run_ui(port=8511, network=True)


def test_pause_keeps_error_on_screen(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Окно ярлыка ждёт Enter и после ошибки, иначе её не успеть прочитать."""
    from tender.cli import main

    def fail(**options: object) -> int:
        raise ValueError("порт занят")

    asked: list[str] = []
    monkeypatch.setattr(launch, "run_ui", fail)
    monkeypatch.setattr("builtins.input", lambda text: asked.append(text) or "")
    assert main(["ui", "--network", "--pause"]) == 1
    assert "порт занят" in capsys.readouterr().out and len(asked) == 1
    assert main(["ui", "--network"]) == 1
    assert len(asked) == 1


def test_page_opens_when_server_answers(monkeypatch: pytest.MonkeyPatch) -> None:
    """Страница открывается один раз и не раньше, чем сервер готов."""
    answers = iter([False, True])
    opened: list[str] = []
    monkeypatch.setattr(launch, "port_busy", lambda port: next(answers))
    monkeypatch.setattr(launch.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(launch.webbrowser, "open", opened.append)
    launch._open_when_ready(8511)
    assert opened == ["http://127.0.0.1:8511"]

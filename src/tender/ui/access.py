"""Пароль для доступа к программе с других компьютеров.

Проверка стоит перед всем сервером: без входа недоступны ни экраны, ни
websocket, ни загрузка и скачивание файлов.

Пароль создаёт программа. Он случайный, около 79 бит, поэтому перебрать его
нельзя, и блокировка после ошибок не нужна: ею посторонний мог бы закрыть вход
самому владельцу. Неверный ответ только задерживается.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import os
import re
import secrets
import time
from pathlib import Path
from urllib.parse import parse_qs

from starlette.datastructures import Headers
from starlette.requests import ClientDisconnect, Request, cookie_parser
from starlette.responses import HTMLResponse, PlainTextResponse, RedirectResponse, Response
from starlette.types import ASGIApp, Receive, Scope, Send

__all__ = ["PasswordGate", "ensure_password", "load_password", "new_password", "password_path"]

# Без похожих знаков (0 и o, 1, i и l): пароль могут диктовать по телефону.
_ALPHABET = "23456789abcdefghjkmnpqrstuvwxyz"
_GROUPS, _GROUP_SIZE = 4, 4
_PASSWORD_RE = re.compile(rf"[{_ALPHABET}]{{{_GROUPS * _GROUP_SIZE}}}")

_COOKIE = "tender_access"
_LIFETIME = 7 * 24 * 3600
_LOGIN_PATH = "/login"
# Ответ «ok» без сведений: по нему запуск узнаёт, что программа уже работает.
_HEALTH_PATH = "/_stcore/health"
_WRONG_DELAY = 1.0
_MAX_FORM = 1024

_PAGE = """<!DOCTYPE html>
<html lang="ru"><head><meta charset="utf-8"><title>Вход</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex">
<style>
body {{background: #171612; color: #f3f0e8; font: 1rem sans-serif; display: grid;
  place-items: center; min-height: 90vh;}}
form {{display: grid; gap: 1rem; width: 18rem;}}
input, button {{font: inherit; padding: .7rem; border-radius: .5rem; border: 1px solid #46443c;}}
input {{background: #201f1b; color: inherit;}}
button {{background: #2f6fde; color: #fff; cursor: pointer;}}
p {{color: #ff8f85; margin: 0;}}
</style></head><body><form method="post" action="/login">
<label for="password">Пароль</label>
<input id="password" name="password" type="password" autocomplete="current-password" autofocus required>
{message}<button>Войти</button></form></body></html>"""


def password_path() -> Path:
    """Файл пароля: вне папки данных, чтобы не уехал вместе с её копией."""
    base = os.environ.get("XDG_CONFIG_HOME", "").strip()
    return (Path(base) if base else Path.home() / ".config") / "tender-analyzer" / "password"


def _plain(text: str) -> str:
    """Пароль без дефисов, пробелов и заглавных букв."""
    return re.sub(r"[\s-]", "", text).lower()


def load_password() -> str:
    """Сохранённый пароль; нет его или он испорчен — ``ValueError``."""
    try:
        text = password_path().read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError) as error:
        raise ValueError(f"пароль для доступа не задан: {error}") from error
    if not _PASSWORD_RE.fullmatch(_plain(text)):
        raise ValueError(f"файл пароля испорчен: {password_path()}")
    return text


def new_password() -> str:
    """Создать пароль и сохранить; прежний и все входы по нему перестают действовать."""
    password = "-".join(
        "".join(secrets.choice(_ALPHABET) for _ in range(_GROUP_SIZE)) for _ in range(_GROUPS)
    )
    path = password_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.unlink(missing_ok=True)
    # Права задаются при создании: файл ни мгновения не виден другим.
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as stream:
        stream.write(password + "\n")
    os.replace(tmp, path)
    return password


def ensure_password() -> str:
    """Сохранённый пароль, а при первом запуске новый."""
    return load_password() if password_path().exists() else new_password()


class PasswordGate:
    """Пропускает к программе только после входа по паролю.

    В подписанную отметку о входе записан адрес сайта, с которого вошли.
    Websocket принимается только с него, поэтому чужая страница в том же
    браузере к программе не подключится, каким бы именем её ни открывали.
    """

    def __init__(self, app: ASGIApp, password: str) -> None:
        self._app = app
        self._password = _plain(password).encode()
        self._key = hashlib.sha256(b"tender-access:" + self._password).digest()

    def _sign(self, text: str) -> str:
        return hmac.new(self._key, text.encode(), hashlib.sha256).hexdigest()

    def _ticket(self, origin: str) -> str:
        """Отметка о входе: срок, отпечаток адреса сайта и подпись."""
        text = f"{int(time.time()) + _LIFETIME}.{self._sign(origin)}"
        return f"{text}.{self._sign(text)}"

    def _origin_mark(self, headers: Headers) -> str | None:
        """Отпечаток адреса из верной отметки либо ``None``, если входа не было."""
        value = cookie_parser(headers.get("cookie", "")).get(_COOKIE, "")
        text, _, sign = value.rpartition(".")
        if not hmac.compare_digest(sign.encode(), self._sign(text).encode()):
            return None
        until, _, mark = text.partition(".")
        return mark if int(until) > time.time() else None

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "lifespan":
            await self._app(scope, receive, send)
        elif scope["type"] == "websocket":
            await self._websocket(scope, receive, send)
        elif scope["type"] == "http":
            await self._http(scope, receive, send)

    async def _websocket(self, scope: Scope, receive: Receive, send: Send) -> None:
        headers = Headers(scope=scope)
        mark = self._origin_mark(headers)
        origin = headers.get("origin", "")
        if mark is None or not hmac.compare_digest(mark, self._sign(origin)):
            await send({"type": "websocket.close", "code": 1008})
            return
        # Адрес уже проверен строже, чем это делает Streamlit: он сравнил бы его
        # с заголовком Host, а роутер может подставить туда внутренний адрес.
        kept = [(name, value) for name, value in scope["headers"] if name != b"origin"]
        await self._app({**scope, "headers": kept}, receive, send)

    async def _http(self, scope: Scope, receive: Receive, send: Send) -> None:
        request = Request(scope, receive)
        path = request.url.path
        if path == _LOGIN_PATH and request.method == "POST":
            await (await self._login(request))(scope, receive, send)
        elif path == _HEALTH_PATH or self._origin_mark(request.headers) is not None:
            await self._app(scope, receive, send)
        elif request.method == "GET" and path == "/":
            await self._page()(scope, receive, send)
        elif request.method == "GET" and path == _LOGIN_PATH:
            await RedirectResponse("/", 303)(scope, receive, send)
        else:
            await PlainTextResponse("Нужен вход", 401)(scope, receive, send)

    def _page(self, message: str = "", status: int = 200) -> Response:
        text = f'<p role="alert">{message}</p>' if message else ""
        return HTMLResponse(
            _PAGE.format(message=text),
            status,
            {
                "Cache-Control": "no-store",
                "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; "
                "form-action 'self'; frame-ancestors 'none'",
            },
        )

    async def _login(self, request: Request) -> Response:
        body = b""
        try:
            async for chunk in request.stream():
                body += chunk
                if len(body) > _MAX_FORM:
                    return PlainTextResponse("Слишком длинный запрос", 413)
        except ClientDisconnect:
            return PlainTextResponse("", 400)
        given = parse_qs(body.decode("utf-8", "replace")).get("password", [""])[0]
        if not hmac.compare_digest(_plain(given).encode(), self._password):
            await asyncio.sleep(_WRONG_DELAY)
            return self._page("Пароль не подошёл", 401)
        origin = request.headers.get("origin", "")
        response = RedirectResponse("/", 303)
        response.set_cookie(
            _COOKIE,
            self._ticket(origin),
            max_age=_LIFETIME,
            httponly=True,
            samesite="lax",
            secure=origin.startswith("https://"),
        )
        return response

"""Только родитель знает локальную модель. У обработчика нет сетевого доступа."""

from __future__ import annotations

import json
import os
import selectors
import signal
import subprocess
import sys
import time
from contextlib import ExitStack, suppress
from pathlib import Path

import httpx

from tender import config
from tender.llm.client import LLMError, _json, completion, listed_model, local_base, request_body
from tender.llm.generation import PROBE_SYSTEM, LimitError, error_kind, generation

from .files import PROJECT, ControlError, directory, isolation, mounts, require


def _sandbox_user(stack: ExitStack) -> int:
    """GNUstep при выводе дат в lsar ищет пользователя по UID. База хоста не нужна."""
    fd = os.memfd_create("sandbox-user")
    stack.callback(os.close, fd)
    os.write(fd, f"worker:x:{os.getuid()}:{os.getgid()}::/tmp/home:/bin/false\n".encode())
    os.lseek(fd, 0, os.SEEK_SET)
    return fd


def command(run: Path | None, fds: tuple[int, ...] = (), readonly=None,
            user_fd: int | None = None) -> list[str]:
    # Не предоставляем ни домашний каталог, ни .git, ни комплект, ни другие прогоны.
    args = ["bwrap", "--unshare-all", "--die-with-parent", "--new-session", "--clearenv",
            "--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp", "--dir", "/tmp/home",
            "--setenv", "HOME", "/tmp/home", "--setenv", "TMPDIR", "/tmp",
            "--setenv", "PATH", "/usr/bin:/bin", "--setenv", "LANG", "C.UTF-8"]
    for name in ("bin", "sbin", "lib", "lib64"):
        args.extend(["--symlink", f"usr/{name}", f"/{name}"])
    if user_fd is not None:
        args.extend(["--ro-bind-data", str(user_fd), "/etc/passwd"])
    if readonly is None:
        # Описание команды без открытия файлов (для проверки настроек).
        for path in mounts():
            args.extend(["--ro-bind", str(path), str(path)])
    else:
        for path, fd in readonly.items():
            args.extend(["--ro-bind-fd", str(fd), str(path)])
    python = PROJECT / ".venv/bin/python"
    # uv может использовать ссылку на минорную версию в своём каталоге интерпретаторов.
    if not Path(sys.base_prefix).is_relative_to("/usr"):
        base = Path(sys.base_prefix).resolve()
        require(python.resolve().is_relative_to(base / "bin"), "Запустите команду из .venv проекта.")
        if python.is_symlink() and python.readlink().is_absolute():
            alias = python.readlink().parent.parent
            require(alias.resolve() == base, "Не найден интерпретатор проекта.")
            if alias != base:
                args.extend(["--symlink", str(base), str(alias)])
    if run is not None:
        data, tenders, gold = fds
        args.extend(["--bind-fd", str(data), str(run),
                     "--ro-bind-fd", str(tenders), str(run / "tenders"),
                     "--ro-bind-fd", str(gold), str(run / "gold")])
    args.extend(["--setenv", config.DATA_DIR_ENV_VAR, str(run or "/tmp/check"),
                 "--setenv", "PYTHONPATH", str(PROJECT / "src"), "--chdir", str(PROJECT),
                 str(python), "-B", "-m", "tender.control.worker"])
    return args


def local_model(provider: str = "strata") -> httpx.Client:
    settings = config.server_defaults(provider)
    return httpx.Client(base_url=local_base(settings.base_url), trust_env=False,
                        follow_redirects=False, timeout=httpx.Timeout(settings.timeout, connect=5))


def _answer(client: httpx.Client, body: dict, model: str, provider: str = "strata") -> dict:
    """Обработчик не выбирает маршрут, параметры генерации, инструменты или заголовки."""
    require(isinstance(body, dict) and body.get("model") == model
            and set(body) == {"model", "messages", "temperature", "response_format"},
            "Запрос к другой модели или с лишними параметрами запрещён.")
    try:
        first, second = body["messages"]
        system, user = first["content"], second["content"]
        schema = body["response_format"]["json_schema"]["schema"]
        require(isinstance(system, str) and isinstance(user, str) and isinstance(schema, dict)
                and body == request_body(model, system, user, schema), "Неверное тело запроса.")
        params = generation(provider, system, user, schema, config.DEFAULT_LLM_MAX_CHARS)
        options = {}
        if system == PROBE_SYSTEM:
            listed_model(client, str(client.base_url).rstrip("/"), model, provider)
            options["timeout"] = httpx.Timeout(15, connect=5)
        response = client.post("chat/completions", json={**body, **params}, **options)
        if response.is_success:
            text, finish, counts = completion(_json(response.content), model)
            if not isinstance(text, (str, type(None))) or not isinstance(finish, str):
                return {"status": 0}
            return {"status": 200, "body": {"model": model, "usage": {
                "prompt_tokens": counts["prompt_tokens"],
                "completion_tokens": counts["completion_tokens"],
                "completion_tokens_details": {"reasoning_tokens": counts["reasoning_tokens"]},
            }, "choices": [{"message": {"content": text}, "finish_reason": finish}]}}
        return {"status": response.status_code, "body": error_kind(response.status_code, response.text)}
    except httpx.TimeoutException:
        return {"status": 0, "timeout": True}
    except (httpx.HTTPError, LLMError, LimitError, TypeError, KeyError, ValueError, RecursionError):
        return {"status": 0}


def _exchange(child, job: dict, client, timeout: float) -> dict:
    # Ограничиваем также незавершённые строки и заполненную входную трубу.
    # Пока отвечает модель, действует отдельный таймаут HTTP.
    reader, writer = child.stdout, child.stdin
    os.set_blocking(reader.fileno(), False)
    os.set_blocking(writer.fileno(), False)
    incoming = bytearray()
    pending = memoryview((json.dumps(job) + "\n").encode())
    deadline = time.monotonic() + timeout
    with selectors.DefaultSelector() as poll:
        poll.register(reader, selectors.EVENT_READ)
        poll.register(writer, selectors.EVENT_WRITE)
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not (events := poll.select(remaining)):
                raise ControlError(f"Нет прогресса обработчика {timeout:g} с. Прогон остановлен.")
            for event, _ in events:
                if event.fileobj is writer:
                    pending = pending[os.write(event.fd, pending):]
                    if not pending:
                        poll.unregister(writer)
                    continue
                chunk = os.read(event.fd, 65536)
                require(chunk, "Обработчик не завершён. Проверьте bubblewrap и место на диске.")
                incoming.extend(chunk)
                while (end := incoming.find(b"\n")) >= 0:
                    message = json.loads(incoming[:end])
                    del incoming[:end + 1]
                    if "result" in message:
                        try:
                            code = child.wait(timeout=min(15, timeout))
                        except subprocess.TimeoutExpired:
                            raise ControlError("Обработчик завис после передачи результата.") from None
                        require(code == 0, "Обработчик завершился с ошибкой.")
                        return message["result"]
                    if "query" in message and not pending:
                        reply = _answer(client, message["query"], job["model"]["model"],
                                        job["model"]["generation"]["provider"])
                        pending = memoryview((json.dumps(reply) + "\n").encode())
                        poll.register(writer, selectors.EVENT_WRITE)
                    else:
                        require(message == {"progress": True}, "Неверное сообщение обработчика.")
                    deadline = time.monotonic() + timeout


def launch(job: dict, run: Path | None) -> dict:
    job = job.copy()
    timeout = job.pop("_timeout", 7200)
    source = job.pop("_source")
    folder = job.pop("_folder")
    with ExitStack() as stack:
        readonly = {}
        for path in mounts():
            fd = os.open(path, os.O_PATH)
            stack.callback(os.close, fd)
            readonly[path] = fd
        isolation(source, folder, paths=[*readonly, *(Path(f"/proc/self/fd/{fd}")
                                                     for fd in readonly.values())])
        fds = ()
        if run is not None:
            pinned = job.pop("_directory")
            pinned.confirm()
            require(pinned.path == run, "Не совпадает каталог обработки.")
            children = [stack.enter_context(directory(run / name, pinned)) for name in ("tenders", "gold")]
            fds = (pinned.fd, *(item.fd for item in children))
        provider = job.get("model", {}).get("generation", {}).get("provider", "strata")
        client = stack.enter_context(local_model(provider))
        user_fd = _sandbox_user(stack)
        child = stack.enter_context(subprocess.Popen(
            command(run, fds, readonly, user_fd), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, pass_fds=(user_fd, *fds, *readonly.values()), start_new_session=True,
            env={"PATH": "/usr/bin:/bin"},
        ))
        try:
            return _exchange(child, job, client, timeout)
        finally:
            # Только созданная здесь группа. Отдельное пространство PID bubblewrap
            # прекращает работу и вложенных утилит при гибели его процесса.
            if child.returncode is None:
                with suppress(ProcessLookupError):
                    os.killpg(child.pid, signal.SIGKILL)
                child.wait()

"""Только родитель знает локальную модель. У обработчика нет сетевого доступа."""

from __future__ import annotations

import json
import socket
import subprocess
import sys
from ipaddress import IPv4Address
from pathlib import Path

import httpx

from tender import config

from .files import PROJECT, ControlError, require


def command(run: Path | None) -> list[str]:
    # Не предоставляем ни домашний каталог, ни .git, ни комплект, ни другие прогоны.
    args = ["bwrap", "--unshare-all", "--die-with-parent", "--new-session", "--clearenv",
            "--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp", "--dir", "/tmp/home",
            "--setenv", "HOME", "/tmp/home", "--setenv", "TMPDIR", "/tmp",
            "--setenv", "PATH", "/usr/bin:/bin", "--setenv", "LANG", "C.UTF-8"]
    for name in ("bin", "sbin", "lib", "lib64"):
        args.extend(["--symlink", f"usr/{name}", f"/{name}"])
    for path in (Path("/usr"), Path("/etc"), PROJECT / "src", PROJECT / ".venv"):
        args.extend(["--ro-bind", str(path), str(path)])
    python = PROJECT / ".venv/bin/python"
    # uv может использовать ссылку на минорную версию в своём каталоге интерпретаторов.
    if not Path(sys.base_prefix).is_relative_to("/usr"):
        base = Path(sys.base_prefix).resolve()
        require(python.resolve().is_relative_to(base / "bin"), "Запустите команду из .venv проекта.")
        args.extend(["--ro-bind", str(base), str(base)])
        if python.is_symlink() and python.readlink().is_absolute():
            alias = python.readlink().parent.parent
            require(alias.resolve() == base, "Не найден интерпретатор проекта.")
            if alias != base:
                args.extend(["--symlink", str(base), str(alias)])
    if run is not None:
        args.extend(["--bind", str(run), str(run)])
        for name in ("tenders", "gold"):
            args.extend(["--ro-bind", str(run / name), str(run / name)])
    args.extend(["--setenv", config.DATA_DIR_ENV_VAR, str(run or "/tmp/check"),
                 "--setenv", "PYTHONPATH", str(PROJECT / "src"), "--chdir", str(PROJECT),
                 str(python), "-B", "-m", "tender.control.worker"])
    return args


def local_model() -> httpx.Client:
    base = httpx.URL(config.DEFAULT_LLM_BASE).copy_with(host=str(IPv4Address(socket.INADDR_LOOPBACK)))
    return httpx.Client(base_url=base, trust_env=False, follow_redirects=False,
                        timeout=config.DEFAULT_LLM_TIMEOUT)


def _answer(client: httpx.Client, body: dict, model: str) -> dict:
    require(body["model"] == model and set(body) <= {"model", "messages", "temperature", "response_format"},
            "Запрос к другой модели запрещён.")
    try:
        response = client.post("chat/completions", json=body)
        if response.is_success:
            result = response.json()
            if result.get("model") == model:
                return {"status": response.status_code, "body": result}
        elif response.is_client_error:
            # Штатный клиент повторяет запрос без JSON-схемы при ответе 4xx.
            return {"status": response.status_code}
    except (httpx.HTTPError, ValueError, AttributeError):
        pass
    return {"status": 0}


def launch(job: dict, run: Path | None) -> dict:
    with local_model() as client, subprocess.Popen(
        command(run), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        text=True, encoding="utf-8", env={"PATH": "/usr/bin:/bin"},
    ) as child:
        try:
            print(json.dumps(job), file=child.stdin, flush=True)
            for line in child.stdout:
                message = json.loads(line)
                if "result" in message:
                    require(child.wait(timeout=15) == 0, "Обработчик завершился с ошибкой.")
                    return message["result"]
                reply = _answer(client, message["query"], job["model"]["model"])
                print(json.dumps(reply), file=child.stdin, flush=True)
        finally:
            if child.poll() is None:
                child.kill()
    raise ControlError("Изолированный обработчик не завершён. Проверьте bubblewrap и место на диске.")

"""Контрольная серия. Только новые каталоги и независимые проверенные копии."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import shutil
import stat
import sys
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from tender import config
from tender.ingest.formats import READABLE_EXTS
from tender.ingest.names import is_service_path
from tender.ingest.overrides import OVERRIDES_NAME
from tender.safe_store import FILES
from tender.schema import PositionList

PROJECT = Path(__file__).resolve().parents[3]
CACHE_KEY = re.compile(r"(llm/[0-9a-f]{64}|ocr/[0-9a-f]{64}-p\d+-tesseract-[0-9a-f]{8})\.json")
RESERVE = 256 * 1024**2
_WORK_FILES = {*FILES, OVERRIDES_NAME, "inventory.json", "bench.csv", "llm.jsonl"}


class ControlError(Exception):
    """Сообщение для владельца без содержимого документов и настроек доступа."""


def require(ok, message: str) -> None:
    if not ok:
        raise ControlError(message)


def checked(path: Path) -> Path:
    require(path.is_absolute() and ".." not in path.parts, "Нужен абсолютный путь без переходов вверх.")
    for part in (*reversed(path.parents), path):
        require(not part.is_symlink(), "Символические ссылки запрещены.")
    require(path.resolve() == path, "Неоднозначный путь.")
    return path


def separate(left: Path, right: Path) -> None:
    require(not left.is_relative_to(right) and not right.is_relative_to(left),
            "Каталоги совпадают или вложены друг в друга.")


def series(path: Path) -> Path:
    checked(path)
    separate(path, PROJECT)
    # При замере эти каталоги могут быть вообще не смонтированы.
    for protected in (config.data_dir(), Path(config.DEFAULT_DATA_DIR).expanduser()):
        separate(path, Path(os.path.abspath(protected)))
    for parent in path.parents:
        require(not (parent / ".git").exists() and not (parent / "kit.json").exists(),
                "Выберите папку вне репозитория и других серий.")
    return path


def selection(names: list[str], count: int | None = None) -> None:
    require(isinstance(names, list) and names, "Выберите хотя бы один пакет.")
    require(count is None or len(names) == count, "Число пакетов не совпадает с ожидаемым.")
    for name in names:
        require(isinstance(name, str) and name == name.strip()
                and re.fullmatch(r"[\w][\w .()№-]*", name) and len(os.fsencode(name)) <= 250,
                "Недопустимый идентификатор пакета.")
    require(len(set(names)) == len(names), "Номера пакетов не должны повторяться.")


def mounts() -> list[Path]:
    paths = [Path("/usr"), PROJECT / "src", PROJECT / ".venv"]
    paths += [Path("/etc") / name for name in ("fonts", "ld.so.cache", "libreoffice", "alternatives")
              if (Path("/etc") / name).exists()]
    base = Path(sys.base_prefix).resolve()
    if not base.is_relative_to("/usr"):
        paths.append(base)
    return paths


def isolation(source: Path, folder: Path, *, paths=None) -> None:
    # При повторном запуске используем зафиксированный абсолютный путь.
    # Не обходим исходный каталог, который может быть уже отключён.
    require(source.is_absolute() and ".." not in source.parts, "Не задан путь защищаемого источника.")
    separate(source, folder)
    for path in mounts() if paths is None else paths:
        for protected in (source, folder, Path(os.path.abspath(config.data_dir()))):
            separate(protected, path)
            separate(protected, path.resolve())


_DIR = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW


@dataclass(frozen=True)
class Directory:
    path: Path
    fd: int

    def confirm(self) -> None:
        require(os.path.samestat(os.fstat(self.fd), checked(self.path).stat()),
                "Каталог назначения подменён.")

    @contextmanager
    def create(self, name: str):
        require(name == Path(name).name and name not in ("", ".", ".."), "Недопустимое имя каталога.")
        self.confirm()
        os.mkdir(name, mode=0o700, dir_fd=self.fd)
        with directory(self.path / name, self) as child:
            yield child


@contextmanager
def directory(path: Path, parent: Directory | None = None):
    """Держим каталог открытым до конца операции. Не следуем ссылкам даже при гонке."""
    if parent:
        fd = os.open(path.name, _DIR, dir_fd=parent.fd)
    else:
        fd = os.open("/", _DIR)
    try:
        if not parent:
            for part in path.parts[1:]:
                child = os.open(part, _DIR, dir_fd=fd)
                os.close(fd)
                fd = child
        pinned = Directory(path, fd)
        pinned.confirm()
        yield pinned
    finally:
        os.close(fd)


@contextmanager
def _open(path: Path):
    with directory(path.parent) as parent:
        fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent.fd)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(fd)
            require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1,
                    "Допустимы только обычные файлы без жёстких ссылок.")
            yield stream


@contextmanager
def _new(root: Directory, relative: Path):
    require(not relative.is_absolute() and ".." not in relative.parts, "Небезопасный путь записи.")
    root.confirm()
    fd = os.dup(root.fd)
    try:
        for part in relative.parent.parts:
            try:
                os.mkdir(part, mode=0o700, dir_fd=fd)
            except FileExistsError:
                pass
            child = os.open(part, _DIR, dir_fd=fd)
            os.close(fd)
            fd = child
        file = os.open(relative.name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                       0o600, dir_fd=fd)
        with os.fdopen(file, "wb") as stream:
            yield stream
    finally:
        os.close(fd)


def read(path: Path):
    with _open(checked(path)) as stream:
        return json.load(stream)


def publish(parent: Directory, name: str, payload: dict) -> None:
    """Запись и публикация в одном закреплённом каталоге, без повторного поиска пути."""
    require(name in {"kit.json", "run.json"}, "Неизвестный протокол.")
    tmp = "." + uuid4().hex
    with _new(parent, Path(tmp)) as stream:
        stream.write(json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False).encode())
        stream.flush()
        os.fsync(stream.fileno())
    parent.confirm()
    os.replace(tmp, name, src_dir_fd=parent.fd, dst_dir_fd=parent.fd)


def _tree(folder: Path):
    for path in sorted(folder.iterdir()):
        info = path.lstat()
        if stat.S_ISDIR(info.st_mode):
            yield from _tree(path)
        else:
            require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1,
                    "В комплекте есть ссылка или специальный файл.")
            yield path


def _hashes(root: Path, paths) -> dict[str, dict]:
    files = {}
    for path in paths:
        with _open(path) as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
            files[str(path.relative_to(root))] = {
                "sha256": digest, "bytes": os.fstat(stream.fileno()).st_size,
            }
    return files


def inputs(root: Path, names: list[str]) -> dict:
    paths = []
    for number, name in enumerate(names, 1):
        raw = checked(root / "tenders" / name / "raw")
        require(raw.is_dir(), f"Пакет №{number} отсутствует или нет каталога raw.")
        docs = [p for p in _tree(raw) if not is_service_path(str(p.relative_to(raw)))]
        require(not any(p.name in _WORK_FILES for p in docs),
                f"В raw пакета №{number} обнаружены рабочие файлы. Проверьте состав исходников.")
        require(any(p.suffix.lower() in READABLE_EXTS and p.stat().st_size for p in docs),
                f"В пакете №{number} нет непустых исходных документов.")
        gold = checked(root / "gold" / f"{name}.json")
        try:
            with _open(gold) as stream:
                reference = PositionList.model_validate_json(stream.read())
            require(reference.tender == name and reference.origin == "gold"
                    and reference.positions and all(p.name.strip() and
                    (p.quantity is None or math.isfinite(p.quantity)) for p in reference.positions),
                    f"Эталон №{number} пуст, некорректен или относится к другому пакету.")
        except (ValueError, OSError):
            raise ControlError(f"Нет корректного JSON-эталона для пакета №{number}.") from None
        paths.extend([*docs, gold])
    return _hashes(root, paths)


def verify(root: Path, expected: dict) -> None:
    checked(root)
    require(_hashes(root, _tree(root)) == expected, "Изменился состав файлов или SHA-256.")
    folders = {parent for key in expected for parent in (root / key).parents if parent != root}
    require(all(not p.is_dir() or p in folders for p in root.rglob("*")), "Лишний каталог в копии.")


def space(path: Path, files: dict, *, run=False) -> None:
    size = sum(item["bytes"] + 4096 for item in files.values())
    needed = RESERVE + size * (3 if run else 1)
    require(shutil.disk_usage(path).free >= needed,
            f"Недостаточно места. Нужно не менее {math.ceil(needed / 1024**2)} МиБ.")


def _copy(source: Path, target: Path, root: Directory) -> None:
    with _open(source) as src, _new(root, target.relative_to(root.path)) as dst:
        shutil.copyfileobj(src, dst, length=1024**2)


def copy_files(source: Path, target: Directory, files: dict) -> None:
    separate(checked(source), checked(target.path))
    require(not os.listdir(target.fd), "Для копии нужна новая пустая папка.")
    for key in files:
        require(not Path(key).is_absolute() and ".." not in Path(key).parts, "Небезопасный путь.")
        _copy(source / key, target.path / key, target)
    target.confirm()
    verify(target.path, files)


def verified_gold(path: Path, expected: dict) -> PositionList:
    # Один буфер для SHA-256 и разбора. Между ними файл повторно не открывается.
    with _open(path) as stream:
        data = stream.read()
    require(hashlib.sha256(data).hexdigest() == expected["sha256"],
            "Подмена входного эталона при загрузке.")
    return PositionList.model_validate_json(data)


def check_inputs(run: Path, files: dict) -> dict:
    """Состав, контрольные суммы и следы замены с возвратом прежнего содержимого."""
    stamps = {}
    try:
        for part in ("gold", "tenders"):
            root = run / part
            subset = {key.split("/", 1)[1]: value for key, value in files.items()
                      if key.startswith(part + "/")}
            verify(root, subset)
            for path in (root, *root.rglob("*")):
                info = path.lstat()
                stamps[path] = (info.st_dev, info.st_ino, info.st_ctime_ns)
    except (OSError, ControlError):
        raise ControlError("Нарушена целостность входных копий документов или эталонов.") from None
    return stamps


def prepare(source: Path, folder: Path, names: list[str], *, count: int | None = None) -> None:
    selection(names, count)
    checked(source)
    separate(source, series(folder))
    require(not folder.exists(), "Папка серии уже есть. Укажите новое имя.")
    require(folder.parent.is_dir(), "Родительская папка не существует.")
    require(not any(source.samefile(parent) for parent in folder.parents),
            "Папка серии фактически находится в источнике.")
    isolation(source, folder)
    with directory(folder.parent) as parent:
        files = inputs(source, names)
        space(folder.parent, files)
        with parent.create(folder.name) as destination:
            with destination.create("kit") as kit:
                copy_files(source, kit, files)
                require(inputs(source, names) == files == inputs(kit.path, names),
                        "Во время подготовки исходники изменились.")
                kit.confirm()
            with destination.create("runs") as runs:
                runs.confirm()
            publish(destination, "kit.json", {"folder": str(folder), "source": str(source),
                                              "names": names, "files": files, "series_id": uuid4().hex})


def load_kit(folder: Path, count: int | None = None) -> dict:
    marker = series(folder) / "kit.json"
    require(marker.is_file(), "Нет готового комплекта. Повторите подготовку в новой папке.")
    kit = read(marker)
    require(kit["folder"] == str(folder), "Комплект перемещён. Подготовьте новую серию.")
    require(kit.get("source"), "Нет сведений об изоляции. Подготовьте новую серию.")
    isolation(Path(kit["source"]), folder)
    if "series_id" in kit:
        require(isinstance(kit["series_id"], str) and re.fullmatch("[0-9a-f]{32}", kit["series_id"]),
                "Некорректный идентификатор серии.")
    selection(kit["names"], count)
    require(inputs(folder / "kit", kit["names"]) == kit["files"], "Комплект изменился.")
    verify(folder / "kit", kit["files"])
    require(checked(folder / "runs").is_dir(), "Нет папки прогонов.")
    return kit


def run_path(folder: Path, run_id: str) -> Path:
    require(re.fullmatch("[0-9a-f]{32}", run_id), "Неверный номер прогона.")
    return checked(series(folder) / "runs" / run_id)


def cache_files(run: Path) -> dict:
    cache = checked(run / "cache")
    if not cache.exists():
        return {}
    files = _hashes(cache, _tree(cache))
    for key in files:
        require(CACHE_KEY.fullmatch(key),
                "В кэше найдены посторонние файлы.")
    return files

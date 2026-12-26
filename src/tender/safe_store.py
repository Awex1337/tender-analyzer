"""Публикация набора файлов. После аварийного выхода восстановление выполняют без запущенных задач."""
from __future__ import annotations

import os
import shutil
from pathlib import Path
from uuid import uuid4

LOCK = ".a8-writing"
PENDING = ".needs-assembly"
EXTRACT = ("positions.json", "works.json", "machines.json", "positions.xlsx",
           "unparsed.md", "dismantled.json", "extract_report.md", "leftovers.json")
ASSEMBLY = ("result.xlsx", "result.json", "rejected.json", "node_details.json", "assemble_report.md")
EDITS = ("edits_lost.json", "edits_reset.json", "edits.json")
DRAWING_REVIEWS = "drawing_conflicts.json"
FILES = EXTRACT + ASSEMBLY + EDITS + (PENDING, "feedback.jsonl", DRAWING_REVIEWS)


def check_ready(wd: Path, *, for_export: bool = False) -> None:
    if (wd / LOCK).exists():
        raise ValueError("Идёт запись или она прервалась. После остановки задач проверьте .a8-writing.")
    if for_export and (wd / PENDING).exists():
        raise ValueError("Извлечение обновлено. Сначала повторите сборку перечня.")


def recover(wd: Path) -> None:
    """Повторяемый откат. Снимок остаётся на месте до последней замены."""
    lock = wd / LOCK
    if not lock.is_dir():
        return
    if (lock / "ready").exists():
        for name in FILES:
            old = lock / name
            target = wd / name
            if old.exists():
                if target.is_file() and target.read_bytes() == old.read_bytes() and (
                    target.stat().st_mtime_ns == old.stat().st_mtime_ns
                ):
                    continue
                tmp = lock / "restore"
                shutil.copy2(old, tmp)
                os.replace(tmp, target)
            else:
                target.unlink(missing_ok=True)
    lock.rename(wd / ".a8" / ("rollback-" + uuid4().hex))


def publish(wd: Path, changes: dict[str, Path | None], *, expected: dict[str, bytes | None] | None = None) -> None:
    """None удаляет устаревший файл. Каждая версия хранит полный предыдущий набор."""
    if not changes.keys() <= set(FILES):
        raise ValueError("Неизвестный файл результата")
    history = wd / ".a8"
    history.mkdir(exist_ok=True)
    lock = wd / LOCK
    try:
        lock.mkdir()
    except FileExistsError:
        check_ready(wd)
        raise
    try:
        for name, value in (expected or {}).items():
            path = wd / name
            if (path.read_bytes() if path.exists() else None) != value:
                raise ValueError("Данные изменились. Обновите страницу и повторите.")
        for name in FILES:
            if (wd / name).exists():
                shutil.copy2(wd / name, lock / name)
        (lock / "ready").touch()
        for name, staged in changes.items():
            if staged is None:
                (wd / name).unlink(missing_ok=True)
            else:
                os.replace(staged, wd / name)
        lock.rename(history / uuid4().hex)
    except BaseException:
        recover(wd)
        raise


if __name__ == "__main__":
    import argparse
    from tender.config import work_dir

    parser = argparse.ArgumentParser(description="Откат прерванной записи при закрытом приложении")
    parser.add_argument("--tender", required=True)
    folder = work_dir(parser.parse_args().tender)
    if not (folder / LOCK).is_dir():
        parser.error("Нет прерванной записи")
    recover(folder)
    print("Предыдущая версия восстановлена")

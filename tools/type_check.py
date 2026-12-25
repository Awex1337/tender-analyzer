"""Сравнить типы файлов, которые определяет программа, с ручными исправлениями.

Опись собирается заново во временной папке без ручных исправлений, данные
тендера не меняются:

    uv run python tools/type_check.py --tender <тендер>
"""

from __future__ import annotations

import argparse
import logging
import sys
import tempfile
from pathlib import Path

from tender.config import work_dir
from tender.ingest.inventory import Inventory
from tender.ingest.overrides import OVERRIDES_NAME, DocOverride, load_overrides
from tender.ingest.pipeline import build_inventory
from tender.workspace import list_tenders, require_tender, tenders_dir

logging.disable(logging.WARNING)  # Экран «Документы» без браузера пишет лишние предупреждения.
from tender.ui.documents import TYPE_LABELS  # noqa: E402


def compare(inv: Inventory, overrides: dict[str, DocOverride]) -> str:
    """Таблица ручных исправлений рядом с ответом программы и итог.

    Args:
        inv: Опись, собранная без ручных исправлений.
        overrides: Ручные исправления тендера.
    """
    by_path = {record.path: record for record in inv.documents}
    lines: list[str] = []
    same = typed = 0
    for path, override in sorted(overrides.items()):
        record = by_path.get(path)
        if record is None or override.doc_type is None:
            continue
        typed += 1
        if record.doc_type is override.doc_type:
            same += 1
            continue
        lines.append(
            f"{path}: программа — {TYPE_LABELS[record.doc_type]},"
            f" вручную — {TYPE_LABELS[override.doc_type]}"
        )
    read = sum(record.relevant for record in inv.documents)
    lines += [
        f"Файлов: {len(inv.documents)}, программа сама берёт в работу: {read}",
        f"Типов исправлено вручную: {typed}, теперь программа определяет так же: {same}",
    ]
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tender", required=True, help="Название или папка тендера.")
    asked = parser.parse_args().tender
    slug = next((t.slug for t in list_tenders() if asked in (t.slug, t.title)), asked)
    try:
        require_tender(slug)
        raw = tenders_dir() / slug / "raw"
        with tempfile.TemporaryDirectory() as folder:
            inv = build_inventory(raw, Path(folder) / "work", slug)
    except (ValueError, OSError) as error:
        print(f"Ошибка: {error}", file=sys.stderr)
        return 1
    print(compare(inv, load_overrides(work_dir(slug) / OVERRIDES_NAME)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

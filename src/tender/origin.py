"""Откуда строка: из технического задания или только из других документов.

Техническое задание — самый надёжный источник: лишнее в нём встречается редко.
Пометка помогает выбрать, что проверить, и на состав перечня не влияет.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path

from tender.ingest.inventory import DocType, load_inventory
from tender.schema import Position

__all__ = ["Origin", "TechFiles", "load_tech_files", "position_origin"]


class Origin(str, Enum):
    """Происхождение строки перечня."""

    TECH = "Из технического задания"
    OTHER = "Из других документов"
    MANUAL = "Добавлена вручную"


@dataclass(frozen=True, slots=True)
class TechFiles:
    """Файлы технического задания в пакете.

    Attributes:
        paths: Пути в описи.
        known: False, когда опись не прочиталась и сказать ничего нельзя.
    """

    paths: frozenset[str] = field(default_factory=frozenset)
    known: bool = True


    @property
    def found(self) -> bool:
        """Есть ли с чем сравнивать: без технического задания строки по источнику не делятся."""
        return bool(self.paths)


def load_tech_files(folder: str | Path) -> TechFiles:
    """Файлы технического задания (технической части) по описи тендера."""
    try:
        documents = load_inventory(Path(folder) / "inventory.json").documents
    except (OSError, ValueError):
        return TechFiles(known=False)
    return TechFiles(frozenset(d.path for d in documents if d.doc_type is DocType.TECH_PART))


def position_origin(position: Position, tech: TechFiles) -> Origin:
    """Происхождение строки; одного места в техническом задании достаточно."""
    if not position.sources:
        return Origin.MANUAL
    if any(source.file in tech.paths for source in position.sources):
        return Origin.TECH
    return Origin.OTHER

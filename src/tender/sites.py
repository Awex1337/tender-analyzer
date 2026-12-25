"""Объекты тендера: к какой подстанции или какому зданию относится строка.

В одном тендере бывает несколько объектов, и одинаковые позиции у них свои: кабель первой
подстанции не повтор кабеля второй. Объект узнаётся по словам документа: по строке-разделу
и подписи таблицы, листу книги, штампу, имени файла или папки и первым страницам. Списка
названий нет: названием считается то, что стоит после слова «ПС», «подстанция», «корпус».

Если в тендере один объект или объект строки неясен, поле остаётся пустым.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from functools import lru_cache
from itertools import groupby
from pathlib import PurePosixPath
from typing import Protocol

from tender.schema import Position, SourceRef

__all__ = ["Row", "assign_sites", "differ", "names_site", "path_sites"]


class Row(Protocol):
    """Строка документа: позиция, работа или машина."""

    site: str | None


#: Виды объектов. Подстанция и здание на ней друг другу не противоречат.
_STATION = "подстанция"
_POINT = "пункт"

#: Напряжение между словом «ПС» и названием: «220 кВ», «110/35/10 кВ».
_VOLTAGE = r"(?:\d{1,3}(?:[.,]\d+)?(?:\s*[/–-]\s*\d{1,3}(?:[.,]\d+)?)*\s*(?:к[Вв]|КВ)?\s*)?"
_WORD = r"[А-ЯЁ][А-Яа-яЁё]+(?:-[А-ЯЁ][А-Яа-яЁё]+)*"
_NAME = rf"{_WORD}(?:[ \t]+{_WORD}){{0,2}}(?:\s?-\s?\d{{1,2}}(?!\d))?"
_QUOTED = r"[«\"“„][^«»\"“”„\n]{2,40}[»\"”“]"

_STATION_RE = re.compile(
    r"(?<![А-Яа-яЁёA-Za-z\d/])(?:ПС|[Пп]одстанци[а-яё]+|ПОДСТАНЦИ[А-ЯЁ]+|[Пп]/ст?)(?![А-Яа-яЁё])"
    rf"[\s-]*{_VOLTAGE}(?:(?P<quoted>{_QUOTED})|№\s*(?P<number>\d{{1,4}})|(?P<name>{_NAME}))"
)
_POINT_RE = re.compile(
    r"(?<![А-Яа-яЁёA-Za-z\d])(?P<kind>РТП|БКТП|КТПН?|ТП|РП|ЦТП|КНС|ВНС)\s*(?P<sign>[-–№]?)\s*№?\s*"
    r"(?P<number>\d{1,5})(?!\d|\s?[.,/xх×-]\s?\d|\s*(?:к[Вв]|кВА|шт))"
)
_BUILDING_RE = re.compile(
    r"(?<![а-яё])(?P<kind>здани[еяю]|корпус[аеу]?|строени[еяю]|дом[аеу]?|цех[аеу]?|"
    r"блок-секци[яию]|котельн(?:ая|ой|ую)|площадк[аеиу]|объект[аеу]?)\s*"
    rf"(?:№\s*(?P<number>\d{{1,4}}[а-я]?)(?![а-яё\d])|(?P<quoted>{_QUOTED})|"
    r"(?P<bare>\d{1,3}[а-я]?)(?![а-яё\d]|\s?[.,/xх×-]\s?\d|\s*(?:к[Вв]|шт|компл|мм|м|этаж))|"
    r"(?-i:(?P<short>[А-ЯЁ]{3,6}(?![А-Яа-яЁё])(?:\s\d{1,3}\s*к[Вв])?)))",
    re.IGNORECASE,
)

#: Начало слова, по которому вид здания узнаётся в любом падеже.
_KIND_LEN = 4
#: После этих слов номер без «№» — не номер объекта, а «объект 2 очереди» и подобное.
_ONLY_SIGNED = ("объект", "площадк", "котельн", "здани")
#: Только эти слова называют здание сокращением: «здание ОПУ».
_SHORT_NAMED = ("здани",)

#: Мощность в обозначении подстанции: «КТП-630» — изделие, а не номер объекта.
_POWERS = frozenset({25, 40, 63, 100, 160, 250, 400, 630, 1000, 1250, 1600, 2500})
#: Напряжение без «кВ»: «РП 10».
_VOLTAGES = frozenset({6, 10, 20, 35, 110, 150, 220, 330, 500, 750})

#: Слова с большой буквы, которые названием не бывают: предлоги и части подстанции,
_NOT_NAMES = frozenset(
    "для на по от до из при или и в с со к о об не ору зру опу кру крун крн рза сспи асу тп рп "
    "апс пс ссо пао оао ооо ао изм инв".split()
)
#: слова документа с любым окончанием («Реконструкция», «Техническая»)
_NOT_NAME_STEMS_RE = re.compile(
    r"(?:спецификац|ведомост|реконструкц|техническ|техперевооруж|строительств|модернизац|"
    r"документ|наименован|оборудован|заказчик|подрядчик|исполнител|комплектн|трансформаторн|"
    r"приложен|примечан|назван|количеств|подраздел|демонтаж|электр)[а-я]*"
    # и короткие слова, от которых бывают названия: «План», но «Планерная», «Том», но «Томская».
    r"|(?:таблиц|формул|ссылк|состав|объем|план|схем|чертеж|лист|том|книг|раздел|глав|част|этап|"
    r"очеред|стади|проект|рабоч|замен|монтаж|материал|кабел|перечен|здани|расчет|общ|систем|"
    r"адрес|филиал|единиц|титул)[а-я]{0,2}"
)

_ENDINGS = tuple(
    sorted(
        "ого его ому ему ыми ими ая яя ой ей ый ий ую юю ое ее ые ие ых их ым им ом ем ою ею "
        "ами ями ах ях ам ям ов ев а я о е у ю ы и ь й".split(),
        key=len,
        reverse=True,
    )
)
_STEM_MIN = 3
#: Название короче этого без слова «ПС» рядом не ищется.
_BARE_MIN = 4
_TOKEN_RE = re.compile(r"[А-ЯЁа-яёA-Za-z]+|\d+")


@dataclass(frozen=True)
class _Key:
    """Название объекта без падежа, кавычек и напряжения."""

    kind: str
    words: tuple[str, ...]
    number: str = ""

    def within(self, other: _Key) -> bool:
        """True, если ``other`` — то же название с лишними словами: «Луговая» и «Луговая Схема»."""
        size = len(self.words)
        return (self.kind, self.number) == (other.kind, other.number) and self.words == other.words[:size]


def _stem(word: str) -> str:
    word = word.lower().replace("ё", "е")
    for ending in _ENDINGS:
        if word.endswith(ending) and len(word) - len(ending) >= _STEM_MIN:
            return word[: -len(ending)]
    return word


def _is_name(word: str) -> bool:
    word = word.lower().replace("ё", "е")
    return word not in _NOT_NAMES and _NOT_NAME_STEMS_RE.fullmatch(word) is None


def _named(kind: str, text: str) -> _Key | None:
    """Ключ названия из слов; слова документа после названия отбрасываются."""
    words: list[str] = []
    number = ""
    for token in _TOKEN_RE.findall(text):
        if token.isdigit():
            number = token
            break
        if not _is_name(token):
            break
        words.append(_stem(token))
    return _Key(kind, tuple(words), number) if words else None


def _station(match: re.Match[str]) -> _Key | None:
    if match["number"]:
        return _Key(_STATION, (), match["number"])
    name = match["quoted"] or match["name"]
    if match["name"] and not match[0].isupper():
        # «ПС ОРУ 110 кВ»: сокращение среди обычных слов — часть подстанции, а не её имя.
        first = _TOKEN_RE.findall(name)[0]
        if first.isupper() and len(first) <= _BARE_MIN:
            return None
    return _named(_STATION, name)


def _point(match: re.Match[str]) -> _Key | None:
    kind, number = match["kind"], int(match["number"])
    signed = "№" in match[0]
    if kind.startswith(("КТП", "БКТП")):
        if number in _POWERS and not signed:
            return None
        kind = "ТП"
    if number in _VOLTAGES and not match["sign"] and not signed:
        return None
    return _Key(_POINT, (kind,), str(number))


def _building(match: re.Match[str]) -> _Key | None:
    word = match["kind"].lower()
    kind = word[:_KIND_LEN]
    if match["number"]:
        return _Key(kind, (), match["number"].lower())
    if match["quoted"]:
        return None if word.startswith("объект") else _named(kind, match["quoted"])
    if match["bare"]:
        return None if word.startswith(_ONLY_SIGNED) else _Key(kind, (), match["bare"].lower())
    if not word.startswith(_SHORT_NAMED) or match[0].isupper():
        return None
    name, _, voltage = match["short"].partition(" ")
    return _Key(kind, (name.lower(),), voltage.rstrip("кКвВ \t"))


_READERS = ((_STATION_RE, _station), (_POINT_RE, _point), (_BUILDING_RE, _building))
#: В штампе и на титуле стоят адреса: «дом 5, корпус 2» там не объект.
_TITLE_READERS = _READERS[:2]


@lru_cache(maxsize=4096)
def _mentions(text: str, title: bool = False) -> tuple[tuple[_Key, str], ...]:
    """Объекты, названные в тексте, и как они там записаны."""
    text = text.replace("_", " ").replace("\xa0", " ")
    found: list[tuple[_Key, str]] = []
    for pattern, read in _TITLE_READERS if title else _READERS:
        for match in pattern.finditer(text):
            if key := read(match):
                found.append((key, " ".join(match[0].split())))
    return tuple(found)


def names_site(text: str | None) -> bool:
    """True, если в тексте назван объект: «ПС 110 кВ Луговая», «Корпус 2»."""
    return bool(text) and bool(_mentions(text))


@lru_cache(maxsize=1024)
def _keys(site: str) -> dict[str, _Key]:
    return {key.kind: key for key, _ in _mentions(site)}


def differ(left: str | None, right: str | None) -> bool:
    """True, если строки относятся к разным объектам. Неясный объект никому не противоречит."""
    if not left or not right or left == right:
        return False
    ours, theirs = _keys(left), _keys(right)
    return any(kind in theirs and theirs[kind] != key for kind, key in ours.items())


class _Registry:
    """Все объекты, названные в документах тендера."""

    def __init__(self) -> None:
        self._written: dict[_Key, Counter[str]] = {}
        self._main: dict[_Key, _Key] = {}

    def add(self, mentions: Iterable[tuple[_Key, str]]) -> None:
        for key, text in mentions:
            self._written.setdefault(key, Counter())[text] += 1

    def main(self, key: _Key) -> _Key:
        """Самая короткая запись того же названия."""
        if key not in self._main:
            same = [other for other in self._written if other.words and other.within(key)]
            self._main[key] = min(same, key=lambda other: len(other.words), default=key)
        return self._main[key]

    def bare(self, text: str) -> set[_Key]:
        """Известные названия в тексте без слова «ПС»: «Схемы (Луговая)»."""
        tokens = _TOKEN_RE.findall(text.replace("_", " "))
        stems = [_stem(token) if token[0].isupper() else "" for token in tokens]
        found: set[_Key] = set()
        for key in self._written:
            size = len(key.words)
            if key.kind != _STATION or not size or len(key.words[0]) < _BARE_MIN:
                continue
            for start in range(len(stems) - size + 1):
                after = tokens[start + size] if start + size < len(tokens) else ""
                if tuple(stems[start : start + size]) == key.words and (not key.number or after == key.number):
                    found.add(self.main(key))
        # «Луговая-2» содержит и «Луговая»: остаётся более точное название.
        return {
            key
            for key in found
            if key.number or not any(other.number and other.words == key.words for other in found)
        }

    def label(self, key: _Key) -> str:
        """Как объект чаще всего записан; полное «ПС 110 кВ …» понятнее, чем «подстанции …»."""
        written = self._written[key]
        text = max(written, key=lambda item: (item.startswith("ПС"), written[item], -len(item)))
        words = text.split()
        while len(words) > 1 and _keys(" ".join(words[:-1])) == _keys(text):
            words.pop()  # слова документа, прилипшие к названию
        text = " ".join(words)
        return text[:1].upper() + text[1:]


def _source(row: Row) -> SourceRef | None:
    if isinstance(row, Position):
        return row.sources[0] if row.sources else None
    if not getattr(row, "file", ""):
        return None
    fields = {name: getattr(row, name, None) for name in ("sheet", "page", "table", "row")}
    return SourceRef(file=row.file, **fields)


def _continue_headings(rows: Sequence[Row]) -> None:
    """Продлить раздел объекта на следующую страницу: таблица PDF продолжается без него."""
    last: tuple[str, int, str] | None = None

    def page_of(row: Row) -> tuple[str, int | None, int | None]:
        source = _source(row)
        return (source.file, source.page, source.table) if source else ("", None, None)

    for (file, page, _), group in groupby(rows, key=page_of):
        table = list(group)
        if page is None:
            last = None
            continue
        own = any(names_site(row.site) or names_site(getattr(row, "section", None)) for row in table)
        if not own and last is not None and last[0] == file and page - last[1] in (0, 1):
            for row in table:
                row.site = last[2]
        ending = table[-1].site
        last = (file, page, ending) if ending else None


class _Reader:
    """Определяет объект строки по словам документов."""

    def __init__(self, rows: Sequence[Row], heads: Mapping[str, str]) -> None:
        self._heads = heads
        self.registry = _Registry()
        files = set(heads)
        for row in rows:
            for text in self._own_texts(row):
                self.registry.add(_mentions(text))
            source = _source(row)
            if source is None:
                continue
            files.add(source.file)
            self.registry.add(_mentions(source.sheet_title or "", title=True))
        for file in sorted(files):
            for part in PurePosixPath(file).parts:
                self.registry.add(_mentions(part))
            self.registry.add(_mentions(heads.get(file, ""), title=True))
        self._files = {file: self._of_file(file) for file in files}

    def path_site(self, file: str) -> str | None:
        """Объект, названный в имени файла или папки."""
        keys = self._single(self._of_path(file)).values()
        return ", ".join(sorted(self.registry.label(key) for key in keys)) or None

    @staticmethod
    def _own_texts(row: Row) -> list[str]:
        """Тексты о самой строке, от ближнего к дальнему: раздел внутри таблицы, подпись, лист."""
        source = _source(row)
        texts = (row.site, getattr(row, "section", None), source.sheet if source else None)
        return [text for text in texts if text]

    def _found(self, text: str, *, title: bool = False, bare: bool = False) -> dict[str, set[_Key]]:
        """Объекты текста по видам. Имя без слова «ПС» считается рядом с другим объектом или при ``bare``."""
        keys = {self.registry.main(key) for key, _ in _mentions(text, title)}
        if bare or any(key.kind == _STATION for key in keys):
            keys |= self.registry.bare(text)
        result: dict[str, set[_Key]] = {}
        for key in keys:
            result.setdefault(key.kind, set()).add(key)
        return result

    def _of_file(self, file: str) -> dict[str, _Key]:
        """Объект файла: по имени, затем по папкам, затем по первым страницам."""
        return self._single([*self._of_path(file), self._found(self._heads.get(file, ""), title=True)])

    def _of_path(self, file: str) -> list[dict[str, set[_Key]]]:
        return [self._found(part, bare=True) for part in reversed(PurePosixPath(file).parts)]

    @staticmethod
    def _single(levels: list[dict[str, set[_Key]]]) -> dict[str, _Key]:
        """Первый уровень, где назван ровно один объект вида: в общем заголовке их перечисляют."""
        chosen: dict[str, _Key] = {}
        for level in levels:
            for kind, keys in level.items():
                if len(keys) == 1:
                    chosen.setdefault(kind, next(iter(keys)))
        return chosen

    def read(self, row: Row) -> dict[str, _Key]:
        """Объекты строки по видам; вид, который назван неоднозначно, пропущен."""
        chosen: dict[str, _Key] = {}
        shared: set[str] = set()
        for text in self._own_texts(row):
            for kind, keys in self._found(text).items():
                if kind in chosen or kind in shared:
                    continue
                if len(keys) == 1:
                    chosen[kind] = next(iter(keys))
                else:
                    shared.add(kind)  # таблица сразу на несколько объектов
        source = _source(row)
        if source is not None:
            title = self._found(source.sheet_title or "", title=True)
            for kind, key in (self._single([title]) | self._files[source.file]).items():
                if kind not in shared:
                    chosen.setdefault(kind, key)
        return chosen


def assign_sites(rows: Sequence[Row], heads: Mapping[str, str]) -> None:
    """Записать в ``site`` каждой строки её объект, если объектов в тендере несколько.

    До вызова в ``site`` лежит текст строки-раздела или подписи таблицы, где назван объект.

    Args:
        rows: Все прочитанные строки в порядке документов; изменяются на месте.
        heads: Начало текста каждого файла по его пути.
    """
    _continue_headings(rows)
    reader = _Reader(rows, heads)
    found = [reader.read(row) for row in rows]
    by_kind: dict[str, set[_Key]] = {}
    for keys in found:
        for kind, key in keys.items():
            by_kind.setdefault(kind, set()).add(key)
    several = [kind for kind, keys in by_kind.items() if len(keys) > 1]
    order = sorted(several, key=lambda kind: (kind != _STATION, kind != _POINT, kind))
    labels = {key: reader.registry.label(key) for kind in several for key in by_kind[kind]}
    for row, keys in zip(rows, found):
        row.site = ", ".join(labels[keys[kind]] for kind in order if kind in keys) or None


def path_sites(heads: Mapping[str, str]) -> dict[str, str]:
    """Объекты, которые названы в путях файлов; файлы без объекта пропущены.

    Args:
        heads: Начало текста каждого файла по его пути: из них известны названия объектов.
    """
    reader = _Reader((), heads)
    return {path: site for path in heads if (site := reader.path_site(path))}

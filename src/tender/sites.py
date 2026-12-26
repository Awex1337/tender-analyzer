"""Объекты тендера: к какой подстанции или какому зданию относится строка.

В одном тендере бывает несколько объектов, и одинаковые позиции у них свои: кабель первой
подстанции не повтор кабеля второй. Объект узнаётся по словам документа: по строке-разделу
и подписи таблицы, листу книги, штампу, имени файла или папки и первым страницам. Списка
названий нет: названием считается то, что стоит после слова «ПС», «подстанция», «корпус».

Если в тендере один объект или объект строки неясен, поле остаётся пустым.

Похожие названия («Полевая 1» и «Полевая 2», «Восточный» и «Восточная») считаются разными
объектами, только если документы сами их различают: перечисляют в одной строке или
пишут в разделах таблиц и папках. Иначе объект один, а о разной записи программа предупреждает.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from functools import lru_cache
from itertools import groupby, product
from pathlib import PurePosixPath
from typing import Protocol

from tender.schema import Position, SourceRef

__all__ = ["Row", "assign_sites", "differ", "names_site", "path_sites"]


class Row(Protocol):
    """Строка документа: позиция, работа или машина."""

    site: str | None
    site_written: str | None


#: Виды объектов. Подстанция и здание на ней друг другу не противоречат.
_STATION = "подстанция"
_POINT = "пункт"

#: Напряжение между словом «ПС» и названием: «220 кВ», «110/35/10 кВ».
_VOLTAGE = r"(?P<volts>\d{1,3}(?:[.,]\d+)?(?:\s*[/–-]\s*\d{1,3}(?:[.,]\d+)?)*\s*(?:к[Вв]|КВ)?\s*)?"
_WORD = r"[А-ЯЁ][А-Яа-яЁё]+(?:-[А-ЯЁ][А-Яа-яЁё]+)*"
_NAME = rf"{_WORD}(?:[ \t]+{_WORD}){{0,2}}(?:\s?-\s?\d{{1,2}}(?!\d))?"
_QUOTED = r"[«\"“„][^«»\"“”„\n]{2,40}[»\"”“]"

_QUOTED_RE = re.compile(_QUOTED)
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
    "апс пс ссо пао оао ооо ао изм инв ат сш тсн кв".split()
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

#: Номер после названия: «Полевая №1», «Полевая 1», «Полевая II». Без дефиса он бывает и чужим:
#: номер страницы, «1Т», «10 кВ», поэтому вплотную к нему не должно стоять буквы или числа.
_ROMAN = {"I": "1", "II": "2", "III": "3", "IV": "4", "V": "5"}
_NUMBER_RE = re.compile(
    r"\s?-\s?(?P<dashed>\d{1,2})(?!\d)|"
    r"[ \t]*(?:(?<=[ \t])|№[ \t]*)(?P<number>\d{1,2}|III|II|IV|I|V)"
    r"(?![A-Za-zА-Яа-яЁё\d]|\s?[.,/xх×–-]\s?\d|-\s?[А-Яа-яЁё]|"
    r"[ \t]*(?:(?:,|[иИ])[ \t]*(?:№[ \t]*)?\d|\d|[кК][Вв]))"
)
_NEXT_WORD_RE = re.compile(r"[ \t]+(?P<word>[A-Za-zА-Яа-яЁё]+)(?P<space>[ \t]?)")
_PREPOSITIONS = frozenset("и в во на с со для по от до к".split())
#: Слова, к которым относится число перед ними: «1 Т», «2 СШ», «1 ЭТАП».
_COUNTED_RE = re.compile(
    r"т|ат|тн|тт|тсн|сш|с|из|шт|(?:сек|этап|очеред|пусков|компл|яче|лист|том|част|раздел|книг|стади|"
    r"трансформатор|автотрансформатор|цеп|ввод|фидер|линии|линия)[а-я]*"
)
#: Второе слово названия с маленькой буквы: «Сосновый бор».
_TAIL_RE = re.compile(r"[ \t]+(?P<word>[а-яё]{3,})(?![А-Яа-яЁёA-Za-z\d])")
_TAIL_END_RE = re.compile(
    r"[ \t]*(?:$|[^а-яё \t]|(?:и|в|во|на|с|со|для|по|от|до|к|из)[ \t])|[ \t]+(?P<next>[а-яё]+)"
)
#: Обычные слова после названия, которые с ним согласованы: «ПС Восточный склад».
_COMMON_RE = re.compile(
    r"(?:склад|щит|шкаф|цех|узел|узл|пункт|насос|привод|корпус|блок|бокс|ввод|вывод|фидер|участ|комплекс|портал|"
    r"ремонт|резерв|трансформатор|автотрансформатор|выключател|разъединител|реактор|провод|шинопровод|контур|"
    r"фундамент|забор|перечень|объект|секци|ячейк|лини|цеп|установк|защит|автоматик|сигнализаци|вентиляци|"
    r"отоплени|освещени|заземлени|устройств|сет[ьи]|связ|част|площадк)[а-я]*"
)
#: Глаголы и краткие причастия после названия: «ПС Восточный подлежит», «выполнен».
_VERB_RE = re.compile(r"[а-яё]{2,}(?:[аеиоуыя]ть|[аеиуюя]т|[ае]н[аоы]?)")

#: Род прилагательного по окончанию. «Луговой» бывает и «ПС Луговой», и «подстанции Луговой».
_FEMALE, _MALE, _MIDDLE = "ж", "м", "с"
_GENDERS = {
    "ая": _FEMALE, "яя": _FEMALE, "ую": _FEMALE, "юю": _FEMALE,
    "ый": _MALE, "ий": _MALE, "ое": _MIDDLE, "ее": _MIDDLE,
    "ого": _MALE + _MIDDLE, "его": _MALE + _MIDDLE, "ому": _MALE + _MIDDLE, "ему": _MALE + _MIDDLE,
    "ой": _FEMALE + _MALE, "ей": _FEMALE + _MALE,
}  # fmt: skip
#: Окончания существительного, которое согласовано с прилагательным этого рода.
_AGREED = {
    "ый": "бвгджзклмнпрстфхцчшщйь", "ий": "бвгджзклмнпрстфхцчшщйь", "ое": "ое", "ее": "ое",
    "ого": "ая", "его": "ая", "ому": "ую", "ему": "ую",
    "ая": "аяь", "яя": "аяь", "ую": "уюь", "юю": "уюь", "ой": "ыие",
}  # fmt: skip
_ADJECTIVE_ENDS = ("ая", "яя", "ый", "ий", "ой", "ое", "ее", "ого", "его", "ому", "ему", "ую", "юю")


@dataclass(frozen=True)
class _Key:
    """Название объекта без падежа, кавычек и напряжения."""

    kind: str
    words: tuple[str, ...]
    number: str = ""
    #: Уточнение, без которого два объекта не различить: второе слово названия и род.
    second: str = ""
    gender: str = ""

    def within(self, other: _Key) -> bool:
        """True, если ``other`` — то же название с лишними словами: «Луговая» и «Луговая Схема»."""
        size = len(self.words)
        return (self.kind, self.number) == (other.kind, other.number) and self.words == other.words[:size]


@dataclass(frozen=True)
class _Mention:
    """Объект, названный в тексте: ключ и подробности записи, которые в ключ не вошли."""

    key: _Key
    text: str
    #: Номер без дефиса и слово с маленькой буквы: часть названия или нет, решают все документы.
    number: str = ""
    number_text: str = ""
    #: За номером нет слова, к которому он мог бы относиться.
    number_firm: bool = False
    second: str = ""
    second_text: str = ""
    #: Слово согласовано с названием, и фраза на нём кончается.
    second_firm: bool = False
    #: Слова ключа точно составляют название: оно в кавычках или «Сосновый бор».
    exact: bool = False
    #: Последнее слово ключа — прилагательное: «Полевая Новая».
    adjective: bool = False
    gender: str = ""
    volts: frozenset[int] = frozenset()
    line: int = 0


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


def _ending(word: str, endings: Iterable[str]) -> str:
    word = word.lower().replace("ё", "е")
    fit = [end for end in endings if word.endswith(end) and len(word) - len(end) >= _STEM_MIN]
    return max(fit, key=len, default="")


def _number_of(rest: str) -> tuple[str, str, bool] | None:
    """Номер сразу после названия, его запись и то, что он не относится к следующему слову."""
    match = _NUMBER_RE.match(rest)
    if match is None:
        return None
    text = " ".join(match[0].split())
    if match["dashed"]:
        return match["dashed"].lstrip("0"), text, True
    value = match["number"]
    if value.isdigit() and int(value) in _VOLTAGES:
        return None
    firm = True
    if following := _NEXT_WORD_RE.match(rest, match.end()):
        word = following["word"].lower()
        if word not in _PREPOSITIONS or not following["space"]:
            if following["word"][0].islower() or _COUNTED_RE.fullmatch(word):
                return None
            firm = False
    return _ROMAN.get(value, value.lstrip("0")), text, firm


def _details(mention: _Mention, names: Sequence[str], rest: str) -> _Mention:
    """Дополнить запись тем, что стоит сразу после названия, и его родом.

    Args:
        mention: Запись; номер в её ключе уже окончательный.
        names: Слова названия, как они написаны.
        rest: Текст документа после названия.
    """
    first = names[0]
    mention = replace(mention, gender=_GENDERS.get(_ending(first, _GENDERS), ""))
    if mention.key.number:
        return mention
    tail = None if mention.exact else _TAIL_RE.match(rest)
    if tail and _is_name(tail["word"]) and _COMMON_RE.fullmatch(tail["word"]) is None:
        word = tail["word"]
        after = _TAIL_END_RE.match(rest, tail.end())
        ends = after is not None and (after["next"] is None or not _is_name(after["next"]))
        agreed = _AGREED.get(_ending(names[-1], _AGREED), "")
        whole = not _ending(word, _ADJECTIVE_ENDS) and _VERB_RE.fullmatch(word) is None
        firm = ends and whole and word[-1] in agreed
        mention = replace(mention, second=_stem(word), second_text=word, second_firm=firm)
        if firm:
            rest = rest[tail.end() :]
    if number := _number_of(rest):
        value, text, firm = number
        # После «Красная горка» номер может относиться ко второму слову, как в «Луговая камера 1».
        firm = firm and (not mention.second_firm or _FEMALE not in mention.gender)
        mention = replace(mention, number=value, number_text=text, number_firm=firm)
    if mention.second_firm and len(names) == 1 and _FEMALE not in mention.gender:
        # «Подстанция» женского рода, поэтому «ПС Сосновый бор» — название из двух слов.
        key = replace(mention.key, words=(*mention.key.words, mention.second))
        text = f"{mention.text} {mention.second_text}"
        mention = replace(mention, key=key, text=text, exact=True, second="", second_text="", second_firm=False)
    return mention


def _station(match: re.Match[str]) -> _Mention | None:
    text = " ".join(match[0].split())
    volts = frozenset(int(number) for number in re.findall(r"(?<![\d.,])\d+", match["volts"] or ""))
    if match["number"]:
        return _Mention(_Key(_STATION, (), match["number"]), text)
    name = match["quoted"] or match["name"]
    names = _TOKEN_RE.findall(name)
    if match["name"] and not match[0].isupper():
        # «ПС ОРУ 110 кВ»: сокращение среди обычных слов — часть подстанции, а не её имя.
        if names[0].isupper() and len(names[0]) <= _BARE_MIN:
            return None
    key = _named(_STATION, name)
    if key is None:
        return None
    mention = _Mention(key, text, exact=bool(match["quoted"]), volts=volts)
    if len(key.words) + bool(key.number) < len(names):
        # После названия уже стоят слова документа: номер и второе слово относятся к ним.
        return replace(mention, gender=_details(mention, names, "").gender)
    mention = replace(mention, adjective=bool(_ending(names[-1], _ADJECTIVE_ENDS)))
    return _details(mention, names, match.string[match.end() :])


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
def _mentions(text: str, title: bool = False) -> tuple[_Mention, ...]:
    """Объекты, названные в тексте, и как они там записаны."""
    text = text.replace("_", " ").replace("\xa0", " ")
    found: list[_Mention] = []
    for pattern, read in _TITLE_READERS if title else _READERS:
        for match in pattern.finditer(text):
            if (item := read(match)) is None:
                continue
            if isinstance(item, _Key):
                item = _Mention(item, " ".join(match[0].split()))
            found.append(replace(item, line=text.count("\n", 0, match.end())))
    return tuple(found)


def names_site(text: str | None) -> bool:
    """True, если в тексте назван объект: «ПС 110 кВ Луговая», «Корпус 2»."""
    return bool(text) and bool(_mentions(text))


@lru_cache(maxsize=1024)
def _parts(site: str) -> dict[str, str]:
    """Объекты из поля ``site`` по видам. В тендере у каждого объекта одна запись."""
    return {found[0].key.kind: part for part in site.split(_JOINT) if (found := _mentions(part))}


def differ(left: str | None, right: str | None) -> bool:
    """True, если строки относятся к разным объектам. Неясный объект никому не противоречит."""
    if not left or not right or left == right:
        return False
    ours, theirs = _parts(left), _parts(right)
    return any(kind in theirs and theirs[kind] != text for kind, text in ours.items())


#: Между объектами разного вида в поле ``site``.
_JOINT = ", "


@dataclass
class _Group:
    """Записи с одним основным названием: один объект или несколько с похожими именами.

    В каждом множестве лежат значения, которые документы сами различают; меньше двух — пусто.
    """

    mentions: list[_Mention] = field(default_factory=list)
    numbers: frozenset[str] = frozenset()
    seconds: frozenset[str] = frozenset()
    genders: frozenset[str] = frozenset()
    #: Объекты, которые названы со словом «ПС»; пусто, если все такие записи неоднозначны.
    known: frozenset[_Key] = frozenset()


class _Registry:
    """Все объекты, названные в документах тендера."""

    def __init__(self) -> None:
        self._written: dict[_Key, Counter[_Mention]] = {}
        #: Названия из файлов, откуда прочитаны строки.
        self._read: set[_Key] = set()
        #: Записи одной строки текста и записи из разделов таблиц и папок.
        self._lines: set[frozenset[_Mention]] = set()
        self._strong: set[_Mention] = set()
        #: Названия без слова «ПС» в путях: ничего не доказывают, но дают повод предупредить.
        self._loose: Counter[_Mention] = Counter()
        self._main: dict[_Key, _Key] = {}
        self._groups: dict[_Key, _Group] = {}
        self._doubts: dict[_Key, _Doubt] = {}

    def add(self, mentions: Sequence[_Mention], *, strong: bool = False, read: bool = True) -> None:
        """Запомнить записи одного текста.

        Args:
            mentions: Объекты текста.
            strong: Текст — раздел таблицы, подпись или папка: разная запись там не случайна.
            read: Из файла прочитаны строки; названия других файлов нужны только для путей.
        """
        for _, line in groupby(sorted(mentions, key=lambda item: item.line), key=lambda item: item.line):
            if len(same := frozenset(replace(item, line=0) for item in line)) > 1:
                self._lines.add(same)
        for mention in mentions:
            mention = replace(mention, line=0)
            self._written.setdefault(mention.key, Counter())[mention] += 1
            if strong:
                self._strong.add(mention)
            if read:
                self._read.add(mention.key)

    def add_path(self, part: str) -> None:
        """Запомнить имя папки или файла, где известное название стоит без слова «ПС»."""
        self._loose.update(self.bare(part, everywhere=True))

    def main(self, key: _Key) -> _Key:
        """Самая короткая запись того же названия."""
        if key not in self._main:
            same = [other for other in self._written if other.words and other.within(key)]
            self._main[key] = min(same, key=lambda other: len(other.words), default=key)
        return self._main[key]

    def _second(self, mention: _Mention, main: _Key) -> str:
        """Слово записи сразу после основного названия."""
        size = len(main.words)
        return mention.key.words[size] if len(mention.key.words) > size else mention.second

    def _group(self, main: _Key) -> _Group:
        if not self._groups:
            groups: dict[_Key, _Group] = defaultdict(_Group)
            for key, written in self._written.items():
                groups[self.main(key)].mentions.extend(written)
            for key, group in groups.items():
                if key.kind == _STATION and key.words:
                    self._tell_apart(key, group)
            self._groups = dict(groups)
            for group in groups.values():
                options = [self._options(mention) for mention in group.mentions]
                group.known = frozenset(key for keys in options if len(keys) == 1 for key in keys)
        return self._groups.get(main) or _Group()

    def _tell_apart(self, main: _Key, group: _Group) -> None:
        """Найти в записях номера, вторые слова и род, которыми документы различают объекты."""
        strong = [mention for mention in group.mentions if mention in self._strong]
        lines = [[item for item in line if self.main(item.key) == main] for line in self._lines]

        def told(sets: Iterable[Iterable[str]]) -> frozenset[str]:
            found = [values for items in sets if len(values := {item for item in items if item}) > 1]
            return frozenset().union(*found)

        if not main.number:
            group.numbers = told(
                [item.number for item in items if self._number_firm(item, main)] for items in (strong, *lines)
            )
        group.genders = told([item.gender for item in items if len(item.gender) == 1] for items in (strong, *lines))
        named = [self._second(item, main) for item in group.mentions if item.exact]
        group.seconds = told([named, *([self._firm_second(item, main) for item in line] for line in lines)])
        # «ПС Полевая и ПС Полевая Новая» в одной строке: два объекта, хотя у первого слова нет.
        for line in lines:
            seconds = {self._firm_second(item, main) for item in line}
            if len(seconds) > 1 and "" in seconds:
                group.seconds |= seconds

    @staticmethod
    def _number_firm(mention: _Mention, main: _Key) -> bool:
        """True, если номер стоит после самого названия, а не после слова документа."""
        return mention.number_firm and (len(mention.key.words) == len(main.words) or mention.exact or mention.adjective)

    def _firm_second(self, mention: _Mention, main: _Key) -> str:
        """Второе слово, если оно похоже на часть названия, а не на слово документа."""
        if len(mention.key.words) > len(main.words):
            word = self._second(mention, main)
            return word if (mention.exact or mention.adjective) and word != main.words[-1] else ""
        return mention.second if mention.second_firm else ""

    def resolve(self, mention: _Mention) -> frozenset[_Key]:
        """Объекты, которые может означать запись; не один, если она неоднозначна."""
        options = self._options(mention)
        if len(options) != 1:
            return options
        (key,) = options
        if key.kind != _STATION or not key.words:
            return options
        group = self._group(self.main(mention.key))
        if key in group.known:
            return options
        if key in self._group(replace(key, second="", gender="")).known:
            return options
        # Папка «Сосновый», а в документах только «Сосновый бор» и «Сосновая»: не угадываем.
        return group.known if len(group.known) > 1 else frozenset()

    def _options(self, mention: _Mention) -> frozenset[_Key]:
        key = self.main(mention.key)
        if key.kind != _STATION or not key.words:
            return frozenset({key})
        if mention.number and not key.number:
            dashed = replace(key, number=mention.number)
            if dashed in self._written:
                key = dashed
        group = self._group(key)
        numbers, seconds, genders = {key.number}, {""}, {""}
        if group.numbers:
            numbers = {mention.number} & group.numbers or group.numbers
        if group.seconds:
            seconds = {self._second(mention, key)} & group.seconds or group.seconds - {""}
            if "" in group.seconds and not self._firm_second(mention, key):
                seconds = {self._second(mention, key)} & group.seconds or {""}
        if group.genders:
            genders = set(mention.gender) & group.genders or group.genders
        options = product(numbers, seconds, genders)
        return frozenset(replace(key, number=n, second=s, gender=g) for n, s, g in options)

    def resolve_all(self, mentions: Iterable[_Mention]) -> dict[_Key, _Mention]:
        """Объекты текста; неоднозначная запись не мешает, если рядом назван один из её объектов."""
        found = sorted(((self.resolve(item), item) for item in mentions), key=lambda pair: len(pair[0]))
        result: dict[_Key, _Mention] = {}
        for keys, mention in found:
            if len(keys) == 1 or not keys & result.keys():
                for key in keys:
                    result.setdefault(key, mention)
        return result

    def bare(self, text: str, *, everywhere: bool = False) -> list[_Mention]:
        """Известные названия в тексте без слова «ПС»: «Схемы (Луговая)».

        Args:
            text: Раздел таблицы, имя файла или папки.
            everywhere: Искать и названия из файлов, откуда строки не прочитаны.
        """
        text = text.replace("_", " ").replace("\xa0", " ")
        tokens = list(_TOKEN_RE.finditer(text))
        stems = [_stem(token[0]) for token in tokens]
        known = self._written if everywhere else self._read
        names = {
            self.main(key).words
            for key in known
            if key.kind == _STATION and key.words and len(key.words[0]) >= _BARE_MIN
        }
        found: list[_Mention] = []
        for words in names:
            size = len(words)
            for start in range(len(stems) - size + 1):
                if not tokens[start][0][0].isupper() or tuple(stems[start : start + size]) != words:
                    continue
                own = [token[0] for token in tokens[start : start + size]]
                end = tokens[start + size - 1].end()
                key = _Key(_STATION, words)
                mention = _details(_Mention(key, " ".join(own)), own, text[end:])
                following = tokens[start + size] if start + size < len(tokens) else None
                if following is not None and following[0][0].isupper() and not mention.second:
                    mention = replace(mention, second=stems[start + size], second_text=following[0])
                if following is not None and following[0].isdigit() and not mention.number:
                    # Номер, известный по записи с дефисом, узнаётся и в «Луговая (2)».
                    if replace(key, number=following[0]) in known:
                        mention = replace(mention, number=following[0], number_text=following[0])
                if key in self._written or replace(key, number=mention.number) in self._written:
                    found.append(mention)
        return found

    def _mentions_of(self, key: _Key) -> Counter[_Mention]:
        plain = replace(key, second="", gender="")
        mains = {plain, replace(plain, number="")}
        found: Counter[_Mention] = Counter()
        for written_key, written in self._written.items():
            if self.main(written_key) in mains:
                for mention, count in written.items():
                    if self.resolve(mention) == {key}:
                        found[mention] += count
        return found

    def _text(self, mention: _Mention, *, number: bool, second: bool, size: int) -> str:
        """Запись объекта без слов документа, прилипших к названию."""
        words = mention.text.split()
        keep = min(len(mention.key.words), size + second)
        while len(words) > 1:
            shorter = _mentions(" ".join(words[:-1]))
            if not shorter or shorter[0].key.number != mention.key.number:
                break
            if len(shorter[0].key.words) < keep or shorter[0].key.words[:keep] != mention.key.words[:keep]:
                break
            words.pop()
        text = " ".join(words)
        if second and mention.second_text and len(mention.key.words) == size:
            text = f"{text} {mention.second_text}"
        if number and mention.number_text and not mention.key.number:
            text = f"{text}{'' if mention.number_text.startswith('-') else ' '}{mention.number_text}"
        text = text.replace(_JOINT, " ")
        return text[:1].upper() + text[1:]

    def _best(self, mentions: Mapping[_Mention, int], key: _Key, *, number: bool, second: bool) -> str:
        """Как объект чаще всего записан; полное «ПС 110 кВ …» понятнее, чем «подстанции …»."""
        size = len(self.main(replace(key, second="", gender="")).words)
        # Сначала записи без слов документа после названия.
        least = min(len(mention.key.words) for mention in mentions)
        written: Counter[str] = Counter()
        for mention, count in mentions.items():
            if len(mention.key.words) == least or second:
                written[self._text(mention, number=number, second=second, size=size)] += count
        return max(written, key=lambda item: (item.startswith("ПС"), written[item], -len(item)))

    def label(self, key: _Key) -> str:
        """Одна запись объекта на весь тендер."""
        mentions = self._mentions_of(key)
        return self._best(mentions, key, number=bool(key.number), second=bool(key.second))

    def written(self, key: _Key, mention: _Mention) -> str | None:
        """Как объект назван у строки, если его записывают по-разному и это могут быть разные объекты."""
        if key.kind != _STATION or not key.words:
            return None
        if key not in self._doubts:
            self._doubts[key] = self._doubt(key)
        doubt = self._doubts[key]
        variant = doubt.variant(mention, self)
        return doubt.texts.get(variant) if variant is not None else None

    def _shaky(self, key: _Key) -> bool:
        """True, если объект отличает от соседнего только номер без дефиса, второе слово или род."""
        for mention in self._mentions_of(key):
            quoted = _QUOTED_RE.search(mention.text) is not None
            if key.gender or (key.number and not mention.key.number):
                return True
            if not quoted and (mention.second_text or mention.text.split()[-1].islower()):
                return True
        return False

    def split(self, keys: Iterable[_Key]) -> list[list[_Key]]:
        """Объекты с похожими именами, которые нигде не перечислены вместе: это мог быть и один."""
        groups: dict[str, list[_Key]] = defaultdict(list)
        for key in keys:
            if key.kind == _STATION and key.words:
                groups[key.words[0]].append(key)
        listed = [
            {key for mention in line if len(found := self.resolve(mention)) == 1 for key in found}
            for line in self._lines
        ]
        return [
            group
            for group in groups.values()
            if len(group) > 1 and any(map(self._shaky, group)) and not any(set(group) <= line for line in listed)
        ]

    def _doubt(self, key: _Key) -> _Doubt:
        mentions = self._mentions_of(key)
        mentions.update({item: count for item, count in self._loose.items() if self.resolve(item) == {key}})
        main = self.main(replace(key, second="", gender=""))
        strong = {mention for mention in mentions if mention in self._strong}
        numbers = {mention.number for mention in mentions} - {""}
        # Один номер бывает номером страницы, поэтому важно, где он стоит.
        numbers_differ = len(numbers) > 1 or len({mention.number for mention in strong}) > 1
        seconds = {self._firm_second(mention, main) for mention in mentions}
        volts = [mention.volts for mention in mentions if mention.volts]
        doubt = _Doubt(
            main=main,
            number=not key.number and numbers_differ,
            second=not key.second and len(seconds) > 1,
            gender=not key.gender and len({mention.gender for mention in mentions if len(mention.gender) == 1}) > 1,
            volts=any(not left & right for left in volts for right in volts),
        )
        groups: dict[tuple[str, ...], Counter[_Mention]] = defaultdict(Counter)
        for mention, count in mentions.items():
            if (variant := doubt.variant(mention, self)) is not None:
                groups[variant][mention] += count
        if len(groups) > 1:
            for variant, items in groups.items():
                number, second = bool(key.number) or doubt.number, bool(key.second) or doubt.second
                doubt.texts[variant] = self._best(items, key, number=number, second=second)
        return doubt


@dataclass
class _Doubt:
    """Чем отличаются записи одного объекта и как выглядит каждая."""

    main: _Key
    number: bool
    second: bool
    gender: bool
    volts: bool
    texts: dict[tuple[str, ...], str] = field(default_factory=dict)

    def variant(self, mention: _Mention, registry: _Registry) -> tuple[str, ...] | None:
        """Отличия этой записи; ``None``, если различать нечего."""
        if not (self.number or self.second or self.gender or self.volts):
            return None
        return (
            mention.number if self.number else "",
            registry._firm_second(mention, self.main) if self.second else "",
            mention.gender if self.gender else "",
            str(max(mention.volts, default="")) if self.volts else "",
        )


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


#: Объекты одного текста по видам и записи, по которым они узнаны.
_Found = dict[str, dict[_Key, _Mention]]
_Chosen = dict[str, tuple[_Key, _Mention]]


class _Reader:
    """Определяет объект строки по словам документов."""

    def __init__(self, rows: Sequence[Row], heads: Mapping[str, str]) -> None:
        self._heads = heads
        self.registry = _Registry()
        read: set[str] = set()
        for row in rows:
            source = _source(row)
            for text in self._own_texts(row):
                # Номера в названиях листов книги бывают порядковыми.
                self.registry.add(_mentions(text), strong=source is None or text != source.sheet)
            if source is None:
                continue
            read.add(source.file)
            self.registry.add(_mentions(source.sheet_title or "", title=True))
        files = read | set(heads)
        for file in sorted(files):
            *folders, name = PurePosixPath(file).parts
            for folder in folders:
                self.registry.add(_mentions(folder), strong=True, read=file in read)
            self.registry.add(_mentions(name), read=file in read)
            self.registry.add(_mentions(heads.get(file, ""), title=True), read=file in read)
        for file in sorted(read or files):
            for part in PurePosixPath(file).parts:
                self.registry.add_path(part)
        self._files = {file: self._of_file(file) for file in (read or files)}

    def path_site(self, file: str) -> str | None:
        """Объект, названный в имени файла или папки."""
        chosen = self._single(self._of_path(file)).values()
        return _JOINT.join(sorted(self.registry.label(key) for key, _ in chosen)) or None

    @staticmethod
    def _own_texts(row: Row) -> list[str]:
        """Тексты о самой строке, от ближнего к дальнему: раздел внутри таблицы, подпись, лист."""
        source = _source(row)
        texts = (row.site, getattr(row, "section", None), source.sheet if source else None)
        return [text for text in texts if text]

    def _found(self, text: str, *, title: bool = False, path: bool = False) -> _Found:
        """Объекты текста по видам. Имя без слова «ПС» считается рядом с другим объектом или в пути."""
        mentions = list(_mentions(text, title))
        if path or any(mention.key.kind == _STATION for mention in mentions):
            mentions += self.registry.bare(text, everywhere=path)
        result: _Found = {}
        for key, mention in self.registry.resolve_all(mentions).items():
            result.setdefault(key.kind, {})[key] = mention
        return result

    def _of_file(self, file: str) -> _Chosen:
        """Объект файла: по имени, затем по папкам, затем по первым страницам."""
        return self._single([*self._of_path(file), self._found(self._heads.get(file, ""), title=True)])

    def _of_path(self, file: str) -> list[_Found]:
        return [self._found(part, path=True) for part in reversed(PurePosixPath(file).parts)]

    @staticmethod
    def _single(levels: list[_Found]) -> _Chosen:
        """Первый уровень, где назван ровно один объект вида: в общем заголовке их перечисляют."""
        chosen: _Chosen = {}
        for level in levels:
            for kind, keys in level.items():
                if len(keys) == 1:
                    chosen.setdefault(kind, next(iter(keys.items())))
        return chosen

    def read(self, row: Row) -> _Chosen:
        """Объекты строки по видам; вид, который назван неоднозначно, пропущен."""
        chosen: _Chosen = {}
        shared: set[str] = set()
        for text in self._own_texts(row):
            for kind, keys in self._found(text).items():
                if kind in chosen or kind in shared:
                    continue
                if len(keys) == 1:
                    chosen[kind] = next(iter(keys.items()))
                else:
                    shared.add(kind)  # таблица сразу на несколько объектов
        source = _source(row)
        if source is not None:
            title = self._found(source.sheet_title or "", title=True)
            for kind, item in (self._single([title]) | self._files[source.file]).items():
                if kind not in shared:
                    chosen.setdefault(kind, item)
        return chosen


def assign_sites(rows: Sequence[Row], heads: Mapping[str, str]) -> list[str]:
    """Записать в ``site`` каждой строки её объект, если объектов в тендере несколько.

    До вызова в ``site`` лежит текст строки-раздела или подписи таблицы, где назван объект.
    В ``site_written`` попадает запись объекта, если похожих записей несколько, а сочтены
    они одним объектом.

    Args:
        rows: Все прочитанные строки в порядке документов; изменяются на месте.
        heads: Начало текста каждого файла по его пути, в том числе файлов без строк.

    Returns:
        Предупреждения о похожих названиях, которые программа не смогла различить.
    """
    _continue_headings(rows)
    reader = _Reader(rows, heads)
    found = [reader.read(row) for row in rows]
    by_kind: dict[str, set[_Key]] = {}
    for chosen in found:
        for kind, (key, _) in chosen.items():
            by_kind.setdefault(kind, set()).add(key)
    several = [kind for kind, keys in by_kind.items() if len(keys) > 1]
    order = sorted(several, key=lambda kind: (kind != _STATION, kind != _POINT, kind))
    labels = {key: reader.registry.label(key) for kind in several for key in by_kind[kind]}
    written: dict[_Key, set[str]] = defaultdict(set)
    for row, chosen in zip(rows, found):
        row.site = _JOINT.join(labels[chosen[kind][0]] for kind in order if kind in chosen) or None
        row.site_written = None
        if _STATION in chosen:
            key, mention = chosen[_STATION]
            row.site_written = reader.registry.written(key, mention)
            if row.site_written:
                written[key].add(row.site_written)
    warnings = [
        f"Похожие названия сочтены одним объектом: {', '.join(sorted(texts))}. Если это разные объекты, "
        "одинаковые строки могли склеиться: проверьте их в «Полном перечне»"
        for texts in written.values()
        if len(texts) > 1
    ]
    warnings += [
        f"Похожие названия сочтены разными объектами: {', '.join(sorted(labels[key] for key in keys))}. "
        "Если это один объект, его строки могут стоять в перечне дважды"
        for keys in reader.registry.split(by_kind.get(_STATION, ()))
    ]
    return warnings


def path_sites(heads: Mapping[str, str]) -> dict[str, str]:
    """Объекты, которые названы в путях файлов; файлы без объекта пропущены.

    Args:
        heads: Начало текста каждого файла по его пути: из них известны названия объектов.
    """
    reader = _Reader((), heads)
    return {path: site for path in heads if (site := reader.path_site(path))}

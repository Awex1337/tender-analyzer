"""Структурные признаки листа расчётов. Формулы Excel не вычисляем."""

from __future__ import annotations

import re
from typing import Any

from openpyxl.utils import get_column_letter

_TOTAL_TITLE = re.compile(r"итого\b|всего(?:\s+по\s+.+)?\s*[:.]?$", re.I)
NOTE_TITLE = re.compile(r"(?:примечани[ея]|(?P<supply>поставка|условия\s+поставки))\s*:?", re.I)
GROUP = re.compile(r"^(?:ОБОРУДОВАНИЕ\s+\d|МАТЕРИАЛ)")
UNIT_TITLE = re.compile(r"(?:ед(?:иниц[аы]?|[-.]?ца)?\.?(?:\s*изм(?:ер(?:ения)?)?\.?)?|еи)", re.I)
_MONEY_TITLE = re.compile(
    r"(цена|стоимость|сумма(?=.*(?:руб|₽|ндс)))(?: за (?:единицу|ед\.?))?"
    r"(?: (?:с|без) ндс)?(?: (?:руб\.?|₽))?", re.I
)
_MONEY = re.compile(r"[+-]?\d[\d\s]*(?:[.,]\d+)?\s*(?:руб\.?|₽)", re.I)
_NUMBER = re.compile(r"[+-]?\d[\d\s]*(?:[.,]\d+)?")
_CURRENCY = re.compile(r"руб|₽|\[\$₽|р\.", re.I)
_FACTOR = r"\d+(?:\.\d+)?"
_BINARY = re.compile(r"=([A-Z]+[1-9]\d*)([*/+-])([A-Z]+[1-9]\d*)")
_CONVERSION = re.compile(rf"=([A-Z]+[1-9]\d*)(?:[*/]({_FACTOR}))?")


def total_heading(name: str) -> bool:
    """Признак возможного итога. Для строки с единицей нужна проверка суммы."""
    return bool(_TOTAL_TITLE.match(name))


def group_title(name: str) -> bool:
    return bool(GROUP.match(name) or re.fullmatch(r"оборудование(?:\s+\d+)?|материалы?", name, re.I))


def money_title(title: str) -> str:
    match = _MONEY_TITLE.fullmatch(" ".join(title.replace(",", " ").split()))
    return match[1].lower() if match else ""


def _formula(value: Any) -> str:
    return str(value).upper().replace("$", "").replace(" ", "")


def _numeric(value: Any) -> bool:
    return type(value) in (float, int)


def _product(expr: str, prices: set[int], qty: int, n: int) -> int | None:
    for price in prices:
        q, p = f"{get_column_letter(qty)}{n}", f"{get_column_letter(price)}{n}"
        if expr in (f"={q}*{p}", f"={p}*{q}"):
            return price
    return None


def money_cells(
    headers: dict[int, str], values: dict[int, Any], cells: tuple, cached: tuple,
    n: int, own: bool,
) -> set[int]:
    """Подписанные цены, произведения количества на цену и их пересчёты."""
    qty = 4 if own else 5
    prices = {i for i, t in headers.items() if i > qty and money_title(t) == "цена"}
    money = set()
    price_refs = {f"{get_column_letter(j)}{n}": j for j in prices}
    parameters = {f"{get_column_letter(j)}{n}" for j, v in values.items()
                  if j > qty and not headers.get(j) and _numeric(v)}
    products = {}
    conversions = {}
    for i, value in values.items():
        if i <= qty:
            continue
        title = headers.get(i, "")
        role = money_title(title)
        cell = cells[i - 1]
        if cell.data_type == "f":
            if cached[i - 1] is not None and not _numeric(cached[i - 1]):
                continue
            expr = _formula(value)
            if role and re.fullmatch(rf"={_FACTOR}(?:[*/+-]{_FACTOR})*", expr):
                money.add(i)
            elif role in {"сумма", "стоимость"}:
                price = _product(expr, prices, qty, n)
                if price:
                    products[i] = price
            currency = not title and _CURRENCY.search(cell.number_format)
            if currency and (pair := _BINARY.fullmatch(expr)):
                # Отдельно проверяем неподписанный вход, даже если результат денежный.
                left, op, right = pair.groups()
                if left in price_refs and right in parameters and op in "*/":
                    products[i] = price_refs[left]
                elif right in price_refs and left in parameters and op in "*-":
                    products[i] = price_refs[right]
            if role or currency:
                match = _CONVERSION.fullmatch(expr)
                if match:
                    conversions[i] = match[1]
        elif role and (_numeric(value) or _NUMBER.fullmatch(str(value)) or _MONEY.fullmatch(str(value))):
            money.add(i)
        elif not own and i == 9 and not title and (
            _MONEY.fullmatch(str(value)) or _numeric(value)
            and str(values.get(2, "")).isdigit() and 3 in values and (4 in values or 5 in values)
            and not any(j in values for j in (6, 7, 8)) and max(values) == i
            and not any(money_title(t) in {"стоимость", "сумма"} for t in headers.values())
        ):
            # Прежняя короткая форма B–E и одна графа цены/примечания I.
            money.add(i)
    for i, price in products.items():
        if price in money or price not in values:
            money.add(i)
    for i, ref in conversions.items():
        if any(cells[j - 1].coordinate == ref for j in money):
            money.add(i)
    return money


def template_costs(
    headers: dict[int, str], values: dict[int, Any], cells: tuple, cached: tuple,
    n: int, money: set[int],
) -> set[int]:
    """Резерв допускается только при пустых входах и нулевом кэше расчёта этой строки."""
    if not str(values.get(2, "")).isdigit() or 4 in values or 5 in values:
        return set()
    costs = {i for i, t in headers.items() if money_title(t) in {"сумма", "стоимость"}}
    if not costs or not costs <= money:
        return set()
    if any(cells[i - 1].data_type != "f" or not _numeric(cached[i - 1])
           or cached[i - 1] != 0 for i in costs):
        return set()
    prices = {i for i, t in headers.items() if money_title(t) == "цена"}
    if values.keys() & prices:
        return set()
    products = {i for i in costs if _product(_formula(values[i]), prices, 5, n)}
    if not products:
        return set()
    for i in costs - products:
        match = _CONVERSION.fullmatch(_formula(values[i]))
        if not match or not any(cells[j - 1].coordinate == match[1] for j in products):
            return set()
    return costs


def total_refs(
    headers: dict[int, str], values: dict[int, Any], cells: tuple, cached: tuple, n: int,
    start: int,
) -> tuple[set[str], set[int]]:
    """Денежный итог по своей графе внутри текущего блока, иногда с коэффициентом."""
    refs = set()
    confirmed = set()
    labels = {j for j, t in values.items() if money_title(headers.get(j, "")) == "цена"
              and re.search("коэфф", str(t), re.I)}
    for i, v in values.items():
        if money_title(headers.get(i, "")) not in {"сумма", "стоимость"}:
            continue
        col = get_column_letter(i)
        match = re.fullmatch(rf"=SUM\({col}(\d+):{col}(\d+)\)(\*E{n})?", _formula(v))
        if cells[i - 1].data_type != "f" or not match or not start < int(match[1]) <= int(match[2]) < n:
            continue
        if match[3]:
            if not (_numeric(values.get(5)) and labels):
                continue
            confirmed.update({5, *labels})
        confirmed.add(i)
        if _numeric(cached[i - 1]):
            refs.add(f"{col}{n}")
    for i, value in values.items():
        if money_title(headers.get(i, "")) not in {"сумма", "стоимость"}:
            continue
        conversion = _CONVERSION.fullmatch(_formula(value))
        if cells[i - 1].data_type == "f" and conversion and conversion[1] in refs:
            if _numeric(cached[i - 1]):
                refs.add(cells[i - 1].coordinate)
                confirmed.add(i)
    return refs, confirmed


def subtotal_ref(cell: Any, cached: Any) -> str | None:
    """Ссылка бокового пересчёта. Её назначение можно проверить только в конце листа."""
    if cell.data_type != "f" or not _numeric(cached) or not _CURRENCY.search(cell.number_format):
        return None
    match = _CONVERSION.fullmatch(_formula(cell.value))
    return match[1] if match else None

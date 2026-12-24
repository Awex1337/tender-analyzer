"""Регистрация проверяющим второй ссылки. Не открывает книгу и не читает эталон."""
import json
import math
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from tender.assemble.drawing import is_grid
from tender.config import work_dir
from tender.normalize import norm_unit
from tender.safe_store import DRAWING_REVIEWS, PENDING, check_ready, publish
from tender.schema import PositionList, SourceRef


def register(args):
    slug = args.tender
    if Path(slug).name != slug or slug in ("", ".", ".."):
        raise ValueError("Укажите имя тендера")
    wd = work_dir(slug)
    check_ready(wd)
    amount = float(args.quantity.replace(",", "."))
    if not math.isfinite(amount) or amount < 0:
        raise ValueError("Неверное количество")
    if min(args.page, args.table, args.row, args.book_row) < 1 or not all(
        v.strip() for v in (args.file, args.book, args.sheet, args.unit, args.author)
    ) or args.file == args.book:
        raise ValueError("Нужны две разные ссылки, единица и автор")
    raw = (wd / "positions.json").read_bytes()
    matches = []
    for p in PositionList.model_validate_json(raw).positions:
        if is_grid(p):
            s = p.sources[0]
            if (s.file, s.page, s.table, s.row) == (args.file, args.page, args.table, args.row):
                matches.append(p)
    if len(matches) != 1:
        raise ValueError("Строка чертежа не найдена или неоднозначна")
    p = matches[0]
    if p.quantity is None or not p.unit or norm_unit(p.unit) != norm_unit(args.unit):
        raise ValueError("Сначала проверьте количество и единицы обоих источников")
    if amount == p.quantity:
        raise ValueError("Количества совпадают, блокировка не нужна")
    source = p.sources[0].model_dump(exclude_none=True)
    value = f"{args.quantity.strip()} {args.unit.strip()}"
    second = SourceRef(file=args.book, sheet=args.sheet, row=args.book_row,
                       snippet=f"{p.name} {p.mark or ''}, {value}. Замечание — {args.author}")
    record = dict(source=source, reference=second.model_dump(exclude_none=True),
                  value=value, author=args.author, original=p.quantity, unit=p.unit)
    path = wd / DRAWING_REVIEWS
    previous = path.read_bytes() if path.exists() else None
    records = json.loads(previous) if previous is not None else []
    for existing in records:
        if existing == record:
            print("Замечание уже зарегистрировано")
            return 0
        if existing["source"] == source:
            raise ValueError("Для строки уже есть другое замечание. Проверьте обе ссылки.")
    records.append(record)
    with TemporaryDirectory(dir=wd) as folder:
        new = Path(folder) / DRAWING_REVIEWS
        new.write_text(json.dumps(records, ensure_ascii=False, indent=2), encoding="utf8")
        pending = Path(folder) / PENDING
        pending.write_text(uuid4().hex, encoding="ascii")
        publish(wd, {PENDING: pending, DRAWING_REVIEWS: new},
                expected={DRAWING_REVIEWS: previous, "positions.json": raw})
    print(f"Зарегистрировано — {p.name}, {p.quantity:g} {p.unit} и {value}. Повторите сборку.")
    return 0


def add_review_command(commands):
    cmd = commands.add_parser("drawing-conflict", help="Зарегистрировать расхождение количества в чертеже и книге")
    for name in ("tender", "file", "book", "sheet", "quantity", "unit", "author"):
        cmd.add_argument("--" + name, required=True)
    for name in ("page", "table", "row", "book-row"):
        cmd.add_argument("--" + name, type=int, required=True)
    cmd.set_defaults(handler=register)

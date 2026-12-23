from tender.assemble.numbered import expand, partition, restore
from tender.evaluate import _match
from tender.schema import Position, SourceRef
from tender.secondary import supplement


def band(code="-ИОС2", file="a", **kwargs):
    data = dict(
        name="Кабель силовой",
        unit="м",
        mark="МГ-Н 2х4 МГ-Н 3х4",
        note="10 / 15",
        flags=["qty_mixed"],
        sources=[
            SourceRef(
                file=file,
                page=1,
                sheet_code=code,
                snippet="1 2 | Кабель | марки | м м | 10 / 15 |",
            )
        ],
    )
    return Position(**(data | kwargs))


def item(name, **kwargs):
    return Position(**(dict(name=name, quantity=1, unit="шт") | kwargs))


def test_first_line_only():
    a = item("Зарядное устройство")
    b = item("ЗУ", characteristics="Требования\nЗарядное устройство")
    assert not supplement([a], [b], [], 80)
    b.characteristics = a.name
    assert supplement([a], [b], [], 80)
    b.unit = "м"
    assert not supplement([a], [b], [], 80)


def test_battery_and_packaging():
    g = [
        item("Комплект тары для утилизации АБ"),
        item("Аккумуляторная батарея", quantity=3),
    ]
    p = item("АБ", characteristics=g[1].name, quantity=3)
    assert supplement(g, [p], [(0, 0, 88)], 80) == [(1, 0, 80)]
    p.qty_conflict = True
    assert supplement(g, [p], [(0, 0, 88)], 80) == [(0, 0, 88)]


def test_same_supplies_different_units_and_systems():
    a = item("Устройство щебня М 400 фр. 5-20", section="А", unit="м3")
    b = item("Щебень М400 фр. 5-20", section="Б", unit="м3")
    assert not supplement([a], [b], [], 80)
    b.section = "А"
    assert not supplement([a, a], [b, b], [], 80)
    assert supplement([a], [b], [], 80)
    b.name = "Щебень М400 фр. 20-40"
    assert not supplement([a], [b], [], 80)


def test_reserve_is_separate():
    a = item("ЗИП МП терминал")
    b = item("Комплект", characteristics="МП терминал")
    assert not supplement([a], [b], [], 80)
    b.note = "Резервный терминал"
    assert supplement([a], [b], [], 80)


def test_incomplete_or_conflicting_band():
    for p in (
        band(mark="МГ-Н 2х4"),
        band(note="10"),
        band(qty_conflict=True),
        band(note="5 / 0"),
    ):
        assert expand(p) == [p]
    p = band()
    p.sources[0].snippet = "1 3 | текст"
    assert expand(p) == [p]


def test_copy_and_header():
    a = band(section="ЗРУ")
    b = band("-ПОС.ТЧ", "b", section="ЗРУ")
    ordinary, blocks = partition([a, b])
    assert not ordinary
    assert [p.quantity for p in blocks[0]] == [10, 15]
    assert all(p.section == "ЗРУ" and len(p.sources) == 2 for p in blocks[0])
    assert a.quantity is None and len(a.sources) == 1


def test_summary_and_detail():
    a = band()
    b = band("-ПЗ.ТЧ", "b", note="11 / 14")
    ordinary, blocks = partition([a, b])
    assert ordinary == [b] and len(blocks) == 1
    assert partition([b]) == ([b], [])
    assert partition([a, band(file="c")])[0] == [a, band(file="c")]


def test_cable_mark_and_ambiguity():
    _, blocks = partition([band()])
    p = blocks[0][0]

    def gold(mark):
        return item("Кабель силовой " + mark, quantity=10, unit="м")

    assert _match([gold("МГ-Н 2х4ок-660")], [p], 80)
    assert not _match([gold("КМГ-Н 2х4"), gold("МГ-Н 2х40")], [p], 80)
    assert not _match([gold("МГ-Н 2х4ок-660"), gold("МГ-Н 2х4мк-1000")], [p], 80)


def test_cabinet_components():
    a = band(
        name="Медиаконвертер SC Планка оптических адаптеров",
        unit="шт",
        section="Шкаф связи",
        mark=None,
    )
    a.sources[0].snippet = "2.1 2.2 | описание | | шт шт | 10 / 15 |"
    ordinary, blocks = partition([a])
    cabinet = item("Шкаф связи")
    assert not ordinary
    assert [p.name for p in restore([cabinet], blocks)] == [
        "Шкаф связи",
        "Медиаконвертер SC",
        "Планка оптических адаптеров",
    ]
    assert all(p.section == "Шкаф связи" for p in blocks[0])

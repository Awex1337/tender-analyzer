"""Только придуманные строки. Для прогонов используем изоляцию и подмены М1-02а."""

import json

import pytest

from tender import bench, cli, config
from tender.control import files, runner
from tender.control.changes import OK, REVIEW, WORSE, compare_list
from tender.control.measurement import counts, detail, totals
from tender.control.report import _ratio, generate
from tender.evaluate import EvaluationTrace, evaluate
from tender.full_list import FullRow, State, full_positions
from tender.schema import Position as P, PositionList, SourceRef, load_positions, save_positions

from test_bench_control import data, lab, output, package, run, snapshot


def measured(gold, pred, full=False):
    reference = PositionList(tender="x", origin="gold", positions=gold)
    positions = full_positions([FullRow(p, State.LISTED) for p in pred]) if full else pred
    result = PositionList(tender="x", origin="pipeline", positions=positions)
    trace = EvaluationTrace()
    report = evaluate(reference, result, trace=trace)
    assert report.model_dump_json() == evaluate(reference, result).model_dump_json()
    return detail(reference, pred, trace, report, "a" * 64)


def test_all_stages_and_original_indices():
    gold = [P(name="Заслонка угловая", quantity=3, unit="шт"),
            P(name="Покрытие деревянных щитов учебных стендов олифой за два раза", quantity=7.35, unit="кг"),
            P(name="Кабель учебный", quantity=20, unit="м", category="material"),
            P(name="Брус металлический", quantity=5), P(name="Кирпич"),
            P(name="Полоса стальная", quantity=95.5, unit="кг")]
    pred = [P(name="Сборка", category="work"), P(name="Олифой покрыть", quantity=7.35, unit="кг"),
            P(name="Кабель учебный", quantity=20.09, unit="м", category="material"),
            P(name="Вышка", category="machine"), P(name="Брус металлический", quantity=4),
            P(name="Малых складных угловых заслонки", quantity=3, unit="шт"),
            P(name="Полоса стальная", quantity=120, unit="м", note="то же количество: 95.5 кг"),
            P(name="Лопата")]
    part = measured(gold, pred)
    assert [(m["gold_index"], m["pred_index"], m["method"], m["score"]) for row in part["rows"]
            if (m := row["match"])] == [(0, 5, "words", 98), (1, 1, "evidence", 16),
                                         (2, 2, "name", 100), (3, 4, "name", 100), (5, 6, "name", 100)]
    assert part["rows"][4]["match"] is None and part["extras"][0]["pred_index"] == 7
    assert part["counts"] == dict(gold=6, pred=6, matched=5, missed=1, extra=1,
                                  quantity_ok=4, quantity_wrong=1, quantity_unknown=0, quantity_mismatches=1,
                                  unit_comparable=4, unit_ok=3, unit_filled=4,
                                  category_comparable=1, category_ok=1, category_filled=1)
    for i in (0, 3):
        ref = [P(name=pred[i].name, category="material")]
        assert measured(ref, pred)["counts"]["matched"] == 0
        full = measured(ref, pred, True)
        match = full["rows"][0]["match"]
        assert match["pred_index"] == i and match["position"]["category"] == pred[i].category
        assert match["category"] is False and full["counts"]["category_filled"] == 0


def test_missing_and_weighted_metrics():
    p = P(name="Труба")
    empty = measured([p], [])["counts"]
    assert "—" in _ratio([empty], ("matched", "pred"))
    known = measured([p, P(name="Трос"), P(name="Брус")], [p])["counts"]
    assert known["quantity_unknown"] == 1 and known["quantity_wrong"] == 0
    assert known["unit_comparable"] == known["category_comparable"] == 0
    assert _ratio([totals([empty, known])], ("matched", "gold")) == "1/4 25.00%"
    assert _ratio([known], ("unit_ok", "unit_comparable")) == "0/0 —"
    ref = P(name="Насос", quantity=5, category="equipment", unit="шт")
    row = measured([ref], [P(name="Насос")])["rows"][0]["match"]
    assert row["quantity"] is None and row["unit"] is False and row["category"] is False


def test_rounding_cannot_hide_losses():
    a = dict(counts=counts([], []), rows=[], extras=[])
    a["counts"].update(gold=100000, matched=90001)
    b = dict(a, counts=dict(a["counts"], matched=90000))
    assert round(90001 / 100000, 3) == round(90000 / 100000, 3)
    assert compare_list(a, b, "full").outcome == WORSE


CABLE = P(name="Кабель", quantity=20, unit="м", category="material")
PUMP = P(name="Насос", quantity=4, unit="шт", category="equipment")


def change(before, after, gold=(CABLE, PUMP), kind="assembled"):
    return compare_list(measured(gold, before), measured(gold, after), kind)


def test_compensation_and_quantity_changes():
    swap = change([CABLE], [PUMP])
    assert swap.outcome == REVIEW
    assert swap.numbers["lost"] == swap.numbers["found"] == swap.numbers["lost_correct"] == 1
    wrong = CABLE.model_copy(update={"quantity": 21})
    assert change([CABLE], [wrong]).outcome == WORSE
    assert change([wrong], [CABLE]).outcome == OK
    offset = change([wrong, PUMP], [CABLE, PUMP.model_copy(update={"quantity": 9})])
    assert offset.outcome == REVIEW and offset.numbers["fixed"] == offset.numbers["spoiled"] == 1
    missing = change([CABLE], [CABLE.model_copy(update={"quantity": None})])
    assert missing.numbers["spoiled"] == 0 and missing.numbers["lost_correct"] == 1
    tolerated = change([CABLE], [CABLE.model_copy(update={"quantity": 20.05})])
    assert tolerated.numbers["changed_amount"] == 1 and tolerated.outcome == OK
    assert change([CABLE], [PUMP, CABLE, P(name="Болт")]).outcome == WORSE


def test_order_duplicates_and_objects():
    a = CABLE.model_copy(update={"site": "Башня"})
    b = CABLE.model_copy(update={"site": "Узел"})
    assert change([CABLE, CABLE, PUMP], [PUMP, CABLE, CABLE], [CABLE, CABLE]).outcome == OK
    diff = change([a, b], [b, a], [CABLE, CABLE])
    assert diff.outcome == REVIEW and diff.numbers["uncertain"] == 2
    assert diff.numbers["replacement"] == 2
    assert "смена — объект" in diff.rows[0].labels
    updated = a.model_copy(update={"unit": "шт", "category": None, "sources": [SourceRef(file="Демо")]})
    labels = change([a], [updated]).rows[0].labels
    assert {"смена — единица", "смена — категория", "смена — источник"} <= set(labels)


@pytest.mark.parametrize("attr", ["site", "mark", "characteristics"])
def test_extra_multisets(attr):
    one, two = [CABLE.model_copy(update={attr: k}) for k in ("А", "Б")]
    assert change([one, two, one], [one, one, two], [PUMP]).outcome == OK
    swap = change([one, one], [two, one], [PUMP])
    assert swap.numbers["gone"] == swap.numbers["added"] == 1 and swap.outcome == REVIEW
    unclear = change([CABLE], [CABLE.model_copy(update={"quantity": 8})], [PUMP])
    assert unclear.numbers["uncertain"] == 2 and unclear.numbers["added"] == 0
    assert unclear.outcome == REVIEW


def test_cli_two_real_control_runs(lab, monkeypatch, capsys):
    # Два варианта результата стадии на одном комплекте из восьми пакетов.
    names = ["alpha"] + [f"private{i}" for i in range(7)]
    for name in names[1:]:
        package(lab.src, name)
    ref = load_positions(lab.src / "gold/private0.json")
    ref.positions.extend([PUMP, P(name="Лестница", quantity=8)])
    save_positions(lab.src / "gold/private0.json", ref)
    original = bench.run_assemble
    version = 0

    def simulated(name, **kwargs):
        result = original(name, **kwargs)
        path = config.work_dir(name) / "result.json"
        rows = load_positions(path)
        if name == "alpha" and version:
            rows.positions[0].name = "Секретная деталь"
            rows.positions[0].site = "Секретный объект"
            rows.positions[0].sources = [SourceRef(file="Секретный документ", snippet="<b>Секретный текст</b>")]
        if name == "private0" and version:
            rows.positions += ref.positions[1:]
            result.positions += 2
        if name == "private1":
            rows.positions[0].quantity = 20 if version else 15
        save_positions(path, rows)
        return result

    monkeypatch.setattr(bench, "run_assemble", simulated)
    first = run(lab, names)
    version = 1
    monkeypatch.setattr(runner, "environment", lambda old=runner.environment():
                        dict(old, commit="b"*40, rules_version=old["rules_version"] + 1))
    second = runner.start(lab.folder, "demo")
    assert first["accepted"] and second["accepted"]
    inputs = [lab.src, lab.folder / "kit", lab.folder / "runs"]
    before = list(map(snapshot, inputs))
    capsys.readouterr()
    for command, ids, status in (("quality", [first["id"]], 0),
                                 ("compare", [first["id"], second["id"]], 3)):
        assert cli.main(["bench-control", command, str(lab.folder), *ids]) == status
        message = capsys.readouterr().out
        for token in (*names, *ids, "Секрет", "Кабель", "Техническая", "demo", str(lab.folder), ".docx"):
            assert token not in message
        assert "П01" in message and "П08" in message and "8/10" in message
    assert "П01 — обнаружено ухудшение" in message and "9/10" in message
    assert "потеряно 1" in message and "исправлено 1" in message
    assert "Итог — обнаружено ухудшение" in message
    assert list(map(snapshot, inputs)) == before
    page = "".join(p.read_text() for p in lab.folder.glob("report-*/details.html"))
    assert "Секретный объект" in page and "&lt;b&gt;Секретный текст" in page
    assert "<b>Секретный текст" not in page
    assert "Секретный документ" in page and "потеряна" in page


def test_equal_runs_and_conditions(lab, monkeypatch):
    first = run(lab)
    old = runner.environment()
    monkeypatch.setattr(runner, "environment", lambda: dict(old, commit="c"*40, rules_version=33))
    second = runner.start(lab.folder, "demo", count=1)
    text, code = generate(lab.folder, [first["id"], second["id"]], count=1)
    assert code == OK and "правила 33" in text and "ухудшений не обнаружено" in text
    other = runner.start(lab.folder, "secret-model", count=1)
    text, code = generate(lab.folder, [first["id"], other["id"]], count=1)
    assert code == REVIEW and "secret-model" not in text and "Различия условий — модель" in text


def test_warning_and_cache(lab):
    package(lab.src, "alpha", "Флубрикс")
    (lab.raw / "Секретный чертёж.dwg").touch()
    first = run(lab)
    assert first["status"] == "проверить"
    second = runner.start(lab.folder, "demo", first["id"], count=1)
    for ids in ([first["id"]], [first["id"], second["id"]]):
        text, code = generate(lab.folder, ids, count=1)
        assert code == REVIEW and "проверить" in text and "Секретный" not in text
    assert "входной кэш" in text and "Флубрикс" not in text
    (output(lab, first) / "work/alpha/logs/llm.jsonl").unlink()
    with pytest.raises(files.ControlError):
        generate(lab.folder, ids, count=1)


@pytest.mark.parametrize("damage", ["doc", "gold", "kit", "pairs", "missing", "result", "csv", "method",
                                    "old", "unfinished", "names", "cache", "tampered"])
def test_damage_rejected(lab, damage):
    first = run(lab)
    second = runner.start(lab.folder, "demo", count=1)
    root = output(lab, second)
    paths = {"doc": next((root / "tenders").rglob("*.docx")), "gold": root / "gold/alpha.json",
             "kit": lab.folder / "kit/gold/alpha.json", "pairs": root / "quality/full/alpha.json",
             "missing": root / "bench" / second["bench_date"] / "alpha.json",
             "result": root / "work/alpha/result.json", "csv": root / "bench.csv"}
    if damage in paths:
        if damage == "missing":
            paths[damage].unlink()
        else:
            paths[damage].write_text("{}")
    elif damage == "cache":
        (root / "cache").mkdir()
        (root / "cache/fake").touch()
    else:
        if damage == "method":
            second["measurement"]["method"] += 1
        elif damage == "old":
            del second["measurement"]
        elif damage == "unfinished":
            second["finished"] = None
        elif damage == "names":
            second["names"][0] = "other"
        else:
            second["files"]["gold/alpha.json"]["sha256"] = "0"*64
        (root.parent / "run.json").write_text(json.dumps(second))
    before = snapshot(lab.folder)
    with pytest.raises((files.ControlError, OSError, ValueError)):
        generate(lab.folder, [first["id"], second["id"]], count=1)
    assert snapshot(lab.folder) == before


def test_compare_failure_never_prints_local_diagnostics(lab, monkeypatch, capsys):
    def broken(*args):
        raise files.ControlError("Секретный текст ошибки")

    monkeypatch.setattr("tender.control.report.load_kit", broken)
    assert cli.main(["bench-control", "compare", str(lab.folder), "a"*32, "b"*32]) == 1
    text = capsys.readouterr().out
    assert "Достоверное сравнение невозможно" in text
    assert all(token not in text for token in ("Секретный", "a"*32, "b"*32, str(lab.folder)))


def test_distinct_versions_do_not_authorize_a_foreign_journal(lab):
    first = run(lab)
    second = runner.start(lab.folder, "demo", count=1)
    root = output(lab, second)
    # Даже при совпадении модели и количества запросов метка привязана к прогону.
    (root / "bench.csv").write_bytes((output(lab, first) / "bench.csv").read_bytes())
    with pytest.raises(files.ControlError):
        runner.summary(lab.folder, second["id"])


def test_repeated_result_without_source_requires_review():
    another = CABLE.model_copy(update={"quantity": 28})
    fixed = CABLE.model_copy(update={"quantity": 25})
    diff = change([another, another], [fixed, another], [fixed])
    assert diff.outcome == REVIEW and diff.numbers["uncertain"] >= 1


@pytest.mark.parametrize("case", ["valid", "worse", "result", "pair", "full", "unit", "category",
                                  "quantity", "gold_index", "missed", "extra", "totals"])
def test_measurements_bound_to_evaluation_inputs(lab, monkeypatch, capsys, case):
    from tender.control import report, worker

    first = run(lab)
    ordinary = worker.run_bench
    assemble = bench.run_assemble

    def modified_result():
        path = config.work_dir("alpha") / "result.json"
        result = load_positions(path)
        result.positions[0].quantity = 900
        save_positions(path, result)

    def before_evaluation(*args, **kwargs):
        result = assemble(*args, **kwargs)
        if case == "worse":
            modified_result()
        return result

    def after_evaluation(*args, **kwargs):
        result = ordinary(*args, **kwargs)
        if case == "result":
            modified_result()
        elif case not in ("valid", "worse"):
            kind = "full" if case == "full" else "assembled"
            path = config.data_dir() / "quality" / kind / "alpha.json"
            part = files.read(path)
            row = part["rows"][0]
            match = row["match"]
            if case == "pair":
                match["pred_index"] = 999
                match["position"]["quantity"] = 900
            elif case == "full":
                match["position"]["quantity"] = 900
            elif case in ("quantity", "unit", "category"):
                match[case] = not match[case]
            elif case == "gold_index":
                row["gold_index"] = -1
            elif case == "missed":
                row["match"] = None
            elif case == "extra":
                part["extras"].append(dict(pred_index=999, position=match["position"]))
            else:
                part["counts"]["quantity_ok"] = 900
            path.write_text(json.dumps(part))
        return result

    monkeypatch.setattr(bench, "run_assemble", before_evaluation)
    monkeypatch.setattr(worker, "run_bench", after_evaluation)
    monkeypatch.setattr(report, "generate", lambda folder, ids: generate(folder, ids, count=1))
    second = runner.start(lab.folder, "demo", count=1)
    healthy = case in ("valid", "worse")
    assert second["status"] == ("успех" if healthy else "ошибка")
    assert second["accepted"] is healthy
    capsys.readouterr()
    assert cli.main(["bench-control", "quality", str(lab.folder), second["id"]]) == (0 if healthy else 1)
    expected = {"valid": 0, "worse": 3}.get(case, 1)
    assert cli.main(["bench-control", "compare", str(lab.folder), first["id"], second["id"]]) == expected
    if not healthy:
        # Проверка чтения не полагается только на новый технический статус.
        from tender.control.quality import Run

        with pytest.raises(files.ControlError):
            Run(second, output(lab, second), {}).package("alpha")


def test_report_changed_between_audit_and_manifest(lab, monkeypatch):
    from tender.control import worker

    original = worker.audit

    def audit_then_damage(result, *args, **kwargs):
        report = original(result, *args, **kwargs)
        (result.report_dir / "alpha.json").write_text("{}")
        return report

    monkeypatch.setattr(worker, "audit", audit_then_damage)
    damaged = run(lab)
    assert damaged["status"] == "ошибка" and not damaged["accepted"]


@pytest.mark.parametrize("size", [1, 5, 9])
def test_flexible_series_cli(lab, monkeypatch, capsys, size):
    names = ["alpha"] + [f"beta{i}" for i in range(1, size)]
    for name in names[1:]:
        package(lab.src, name)
    package(lab.src, "unused")
    if size == 5:
        package(lab.src, "alpha", "Флубрикс")
    gold = load_positions(lab.gold)
    gold.positions.append(PUMP)
    save_positions(lab.gold, gold)

    def command(action, *args):
        assert cli.main(["bench-control", action, str(lab.folder), *args]) == 0
        return capsys.readouterr().out

    replies = iter([" ".join(map(str, range(size, 0, -1))), "да"])
    monkeypatch.setattr("builtins.input", lambda _: next(replies))
    preview = command("prepare")
    assert f"(всего {size})\n" + "\n".join(reversed(names)) in preview
    command("check", "--model", "demo")
    command("run", "--model", "demo")
    root, = (lab.folder / "runs").iterdir()
    first = runner.summary(lab.folder, root.name)
    assert first["count"] == size and first["names"] == names[::-1]
    assert f"Выбрано {size}, обработано {size}," in command("summary", root.name)
    text = command("quality", root.name)
    assert f"П{size:02} | " in text and f"П{size + 1:02} | " not in text
    total = text.split("Всего | ")[1]
    assert total.startswith(f"{size} | 1 | 0 | ")
    assert f"{size}/{size + 1} {100 * size / (size + 1):.2f}%" in total
    summary, = lab.folder.glob("report-*/summary.txt")
    assert summary.read_text() == text.strip()
    page = summary.with_name("details.html").read_text()
    assert page.count("<details><summary>П") == size and "unused" not in page
    if size == 5:
        assert first["cache"]
        before = snapshot(root)
        command("run", "--model", "demo")
        second, = set(root.parent.iterdir()) - {root}
        comparison = command("compare", root.name, second.name)
        assert "ухудшений не обнаружено" in comparison and "5/6" in comparison
        command("run", "--model", "demo", "--cache-from", root.name)
        third, = set(root.parent.iterdir()) - {root, second}
        cached = runner.summary(lab.folder, third.name)
        assert cached["initial_cache"] == first["cache"] and cached["packages"][-1]["cache_hits"]
        assert snapshot(root) == before


def test_legacy_eight_without_series_id(lab):
    names = ["alpha"] + [f"beta{i}" for i in range(7)]
    for name in names[1:]:
        package(lab.src, name)
    first = run(lab, names)
    marker = lab.folder / "kit.json"
    protocol = output(lab, first).parent / "run.json"
    for path in (marker, protocol):
        value = files.read(path)
        del value["series_id"]
        path.write_text(json.dumps(value))
    before = snapshot(lab.folder)
    assert runner.check(lab.folder, "demo")["health"]["ready"]
    second = runner.start(lab.folder, "demo")
    text, code = generate(lab.folder, [first["id"], second["id"]])
    assert code == OK and "8/8" in text
    after = snapshot(lab.folder)
    assert all(after[key] == value for key, value in before.items())


def test_identical_inputs_in_other_series(lab):
    first = run(lab)
    other = lab.folder.with_name("other")
    files.prepare(lab.src, other, ["alpha"])
    second = runner.start(other, "demo")
    assert second["accepted"] and first["files"] == second["files"]
    foreign = files.run_path(other, second["id"])
    foreign.rename(lab.folder / "runs" / second["id"])
    with pytest.raises(files.ControlError):
        generate(lab.folder, [first["id"], second["id"]])
    with pytest.raises(files.ControlError):
        runner.start(lab.folder, "demo", second["id"])


def test_shortened_protocol_and_csv_cannot_reduce_series(lab):
    package(lab.src, "beta")
    report = run(lab, ["alpha", "beta"])
    root = output(lab, report)
    report["packages"].pop()
    report["names"].pop()
    report["count"] = 1
    (root.parent / "run.json").write_text(json.dumps(report))
    csv = root / "bench.csv"
    csv.write_bytes(b"".join(csv.read_bytes().splitlines(keepends=True)[:2]))
    with pytest.raises(files.ControlError):
        runner.summary(lab.folder, report["id"])
    with pytest.raises(files.ControlError):
        generate(lab.folder, [report["id"]])
    with pytest.raises(files.ControlError):
        runner.start(lab.folder, "demo", report["id"])

"""Обезличенная сводка и отдельная локальная расшифровка без внешних ресурсов."""

from collections import Counter
from html import escape
from pathlib import Path
from uuid import uuid4

from .changes import OK, OUTCOMES, REVIEW, Change, compare_list
from .files import _new, directory, load_kit, require
from .measurement import LISTS, METHOD, RATIOS
from .quality import checked_totals, different_conditions, load_run

_TITLES = {"assembled": "Основной", "full": "Полный"}
_METHODS = {"name": "название", "words": "слова", "evidence": "количество и материал"}
_CHECK = {True: "да", False: "нет", None: "—"}


def _technical(p: dict) -> str:
    # Только проверенные протоколом числа, хеш Git и закрытый набор статусов.
    cache = "копия" if p["cache_from"] else "пустой"
    dirty = ", есть правки" if p["dirty"] else ""
    usage = [sum(item[key] for item in p["packages"])
             for key in ("llm_calls", "cache_hits", "ocr_pages", "ocr_cache_hits")]
    return (f"{p['commit'][:12]}{dirty}, правила {p['rules_version']}, технически — {p['status']}, "
            f"кэш {cache}, модель {usage[0]} выз., {usage[1]} из кэша, "
            f"OCR {usage[2]} стр., {usage[3]} из кэша")


def _delta(values):
    if len(values) == 1:
        return str(values[0])
    a, b = values
    return f"{a}→{b}({b-a:+})"


def _ratio(values, keys):
    num, den = keys
    percentages, labels = [], []
    for part in values:
        n, d = part[num], part[den]
        percent = 100 * n / d if d else None
        percentages.append(percent)
        labels.append(f"{n}/{d} " + ("—" if percent is None else f"{percent:.2f}%"))
    text = "→".join(labels)
    if len(values) == 2 and None not in percentages:
        text += f" ({percentages[1]-percentages[0]:+.2f} п.п.)"
    return text


def _metrics(values: list[dict]) -> str:
    fields = {"строк": "pred", "пар": "matched", "пропусков": "missed", "лишних": "extra",
              "верных": "quantity_ok", "несовп.": "quantity_mismatches",
              "без данных": "quantity_unknown"}
    text = [f"{label} {_delta([v[key] for v in values])}" for label, key in fields.items()]
    for label, keys in RATIOS.items():
        text.append(f"{label} {_ratio(values, keys)}")
    return " · ".join(text)


def _changes(numbers):
    fields = {"найдено": "found", "потеряно": "lost", "исправлено": "fixed",
              "испорчено": "spoiled", "утрачено верных": "lost_correct",
              "лишние +": "added", "−": "gone"}
    for label, key in (("замен", "replacement"), ("без смены оценки", "changed_amount"),
                       ("смена наличия количества", "unknown_change"), ("неоднозначно", "uncertain"),
                       ("изменено лишних", "extra_changed"), ("смена полей", "fields")):
        if numbers[key]:
            fields[label] = key
    return ", ".join(f"{label} {numbers[key]}" for label, key in fields.items())


_COLUMNS = {"строк": "pred", "пропусков": "missed", "лишних": "extra",
            "несовп.": "quantity_mismatches", "без данных": "quantity_unknown"}


def _line(values):
    main = [v["assembled"] for v in values]
    full = [v["full"] for v in values]
    cells = [str(main[0][key]) if len(main) == 1 else f"{main[1][key] - main[0][key]:+}"
             for key in _COLUMNS.values()]
    ratios = [(main, pair) for pair in RATIOS.values()] + [(full, RATIOS["полнота"])]
    for parts, (num, den) in ratios:
        if len(parts) == 1:
            cells.append(_ratio(parts, (num, den)))
        else:
            a, b = parts
            delta = f"{b[num]-a[num]:+}"
            points = "—"
            if a[den] and b[den]:
                points = f"{100 * (b[num]/b[den] - a[num]/a[den]):+.2f}"
            cells.append(f"{delta} ({points})")
    return " | ".join(cells)


def _block(label, versions, differences, code):
    if not differences:
        return label + " | " + _line(versions)
    lines = [label + " — " + OUTCOMES[code], "до | " + _line(versions[:1]),
             "после | " + _line(versions[1:]), "Δ | " + _line(versions)]
    for kind in LISTS:
        numbers = differences[kind]
        if any(numbers.values()) or label == "Всего":
            lines.append(_TITLES[kind] + " · " + _changes(numbers))
    return "\n".join(lines)


def _position(p):
    if not p:
        return "—"
    title = " ".join(str(p[k]) for k in ("name", "mark", "characteristics", "gost") if p[k])
    quantity = p["quantity"] if p["quantity"] is not None else "—"
    parts = [title, f"{quantity} {p['unit'] or '—'} · {p['category'] or '—'}",
             "Объект — " + (p["site"] or p["site_written"] or "—")]
    for key in ("site_written", "section", "group", "unit_raw", "note", "quantity_by_source", "branch"):
        if p[key]:
            parts.append(str(p[key]))
    for source in p["sources"]:
        parts.append(" · ".join(str(v) if k in ("file", "snippet") else f"{k} {v}"
                                for k, v in source.items() if v is not None and v is not False))
    return "<br>".join(escape(part) for part in parts)


def _prediction(match):
    if match is None:
        return "—"
    title = f"№ {int(match['pred_index'])}"
    if "method" in match:
        checks = " / ".join(_CHECK[match[k]] for k in ("quantity", "unit", "category"))
        title += f" · {_METHODS[match['method']]} · {checks}"
    return f"<b>{title}</b><br>" + _position(match["position"])


def _table(rows, comparison):
    body = []
    for gold, change in rows:
        label = ", ".join(change.labels)
        if change.review:
            label += " · проверить"
        ref = "" if gold is None else f"№ {int(gold['gold_index'])}<br>" + _position(gold["gold"])
        left = f"<td>{_prediction(change.before)}</td>" if comparison else ""
        body.append(f"<tr><td>{label}</td><td>{ref}</td>{left}<td>{_prediction(change.after)}</td></tr>")
    if not body:
        return ""
    headers = "<th>До</th><th>После</th>" if comparison else "<th>Результат</th>"
    return ("<table><thead><tr><th>Событие</th><th>Эталон</th>" + headers
            + "</tr></thead><tbody>" + "".join(body) + "</tbody></table>")


def _details(kind, parts, diff):
    metrics = _metrics([p["counts"] for p in parts])
    sections = [f"<h3>{_TITLES[kind]}</h3><p>{metrics}</p>"]
    rows = parts[-1]["rows"]
    if diff:
        sections.append(f"<p>{OUTCOMES[diff.outcome]} · {', '.join(diff.reasons)} {_changes(diff.numbers)}</p>")
        changed, same = [], []
        for row, change in zip(rows, diff.rows, strict=True):
            target = same if change.labels in (["найдена в обоих"], ["пропущена в обоих"]) else changed
            target.append((row, change))
        sections.append(_table(changed, True))
        sections.append(_table([(None, c) for c in diff.extras if c.labels != ["без изменений"]], True))
        sections.append("<details><summary>Без изменений</summary>")
        sections.append(_table(same + [(None, c) for c in diff.extras if c.labels == ["без изменений"]], True))
        sections.append("</details>")
    else:
        all_rows = [(row, Change(None, row["match"], ["найдена" if row["match"] else "пропущена"]))
                    for row in rows]
        all_rows.extend((None, Change(None, item, ["лишняя"])) for item in parts[0]["extras"])
        sections.append(_table(all_rows, False))
    return "".join(sections)


_HEADER = """<!doctype html><html lang="ru"><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<title>Контрольный замер</title><style>
body{font:16px/1.4 system-ui;margin:2em;color:#173040}table{width:100%;table-layout:fixed}
td,th{vertical-align:top;text-align:left;padding:.6em;overflow-wrap:anywhere}
th{position:sticky;top:0;background:#15364c;color:white}tr:nth-child(even){background:#eef5f8}
summary{cursor:pointer;font-weight:bold}details{padding:.5em}pre{white-space:pre-wrap}
</style><h1>Контрольный замер · только для владельца</h1>
<p>Индексы с нуля. Проверки пары по порядку — количество / единица / категория.
Прочерк означает отсутствие данных. В полном перечне вид работы или машины показан
по исходной строке, при сверке категория снята.</p>"""


def generate(folder: Path, ids: list[str], *, count: int | None = None) -> tuple[str, int]:
    require(1 <= len(ids) <= 2 and len(set(ids)) == len(ids), "Нужны разные прогоны.")
    kit = load_kit(folder, count)
    require(not (folder / ".git").exists(), "Отчёт внутри репозитория запрещён.")
    runs = [load_run(folder, run_id, kit) for run_id in ids]
    compare = len(runs) == 2
    header = [f"Методика {METHOD} · автоматический режим · температура 0 · Tesseract"]
    code = OK
    local = []
    for run in runs:
        p = run.protocol
        header.append(_technical(p))
        if not p["accepted"]:
            code = REVIEW
        local.append(f"<p>Прогон {p['id']} · {escape(p['model']['model'])} · {escape(str(p['ocr']))}</p>")
    if compare:
        conditions = different_conditions(*(run.protocol for run in runs))
        if conditions:
            code = REVIEW
        header.append("Различия условий — " + (", ".join(conditions) or "нет по протоколам"))
    header.append("Полнота без отсутствующих в документах недоступна, нет проверенной разметки. "
                  "Несовпадения включают пары без данных.")
    if compare:
        header.append("Δ — изменение числа строк, для долей — изменение числителя (п.п.). "
                      "События без изменений по пакетам опущены.")
    header.append(" | ".join(["Пакет", *_COLUMNS, *RATIOS, "полнота полного"]))
    packages = [[] for _ in runs]
    events = {k: Counter() for k in LISTS} if compare else {}
    blocks = []
    for i, name in enumerate(kit["names"]):
        label = f"П{i + 1:02}"
        versions = [run.package(name) for run in runs]
        values = [{k: part[k]["counts"] for k in LISTS} for part in versions]
        for items, item in zip(packages, values, strict=True):
            items.append(item)
        diffs = {}
        package_code = OK
        local.append(f"<details><summary>{label} · {escape(name)}</summary>")
        for kind in LISTS:
            parts = [v[kind] for v in versions]
            diff = compare_list(*parts, kind) if compare else None
            if diff:
                package_code = max(package_code, diff.outcome)
                diffs[kind] = diff.numbers
                events[kind].update(diff.numbers)
            local.append(_details(kind, parts, diff))
        local.append("</details>")
        blocks.append(_block(label, values, diffs, package_code))
        code = max(code, package_code)
    series = [checked_totals(items, run) for items, run in zip(packages, runs, strict=True)]
    blocks.append(_block("Всего", series, events, code))
    if compare:
        blocks.append("Итог — " + OUTCOMES[code] + ". Решение принимает владелец.")
    summary = "\n".join(header + blocks)
    total = "".join(f"<p>{_TITLES[k]} · {_metrics([v[k] for v in series])}</p>" for k in LISTS)
    page = _HEADER + "<pre>" + escape(summary) + "</pre>" + total + "".join(local) + "</html>"
    with directory(folder) as root, root.create("report-" + uuid4().hex) as dest:
        for file, content in (("details.html", page), ("summary.txt", summary)):
            with _new(dest, Path(file)) as stream:
                stream.write(content.encode())
        dest.confirm()
    return summary, code

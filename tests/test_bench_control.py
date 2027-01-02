"""Только вымышленные пакеты. HTTP и движок распознавания заменены в тестах."""

import json
import shutil
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from docx import Document
from PIL import Image

from pdf_helpers import make_scan_pdf
from record_helpers import unmatched_merge_doc, word_table
from tender import bench, cli, config
from tender.control import files, launch, runner, worker
from tender.control.files import ControlError, load_kit, prepare, run_path
from tender.ingest.classify import RULES_VERSION
from tender.ingest.inventory import load_inventory, sha256_file
from tender.schema import Position, PositionList, save_positions


def snapshot(folder):
    return {str(p.relative_to(folder)): sha256_file(p) if p.is_file() else None
            for p in folder.rglob("*")}


def package(source, name, item="Кабель учебный"):
    raw = source / "tenders" / name / "raw"
    raw.mkdir(parents=True, exist_ok=True)
    doc = Document()
    doc.add_paragraph("Техническая часть")
    table = doc.add_table(rows=0, cols=4)
    for row in [("№ п/п", "Наименование", "Ед. изм.", "Количество"), ("1", item, "м", "20")]:
        for cell, text in zip(table.add_row().cells, row):
            cell.text = text
    doc.save(raw / "Техническая часть.docx")
    reference = PositionList(tender=name, origin="gold", positions=[Position(name=item, quantity=20)])
    save_positions(source / "gold" / f"{name}.json", reference)
    return raw


@pytest.fixture
def data(tmp_path, monkeypatch):
    src = tmp_path / "source"
    monkeypatch.setenv(config.DATA_DIR_ENV_VAR, str(src))
    monkeypatch.delenv(config.LLM_BASE_ENV_VAR, raising=False)
    return SimpleNamespace(src=src, folder=tmp_path / "series", raw=package(src, "alpha"),
                           gold=src / "gold/alpha.json")


_PROGRAMS = {k: "1" for k in ("tesseract", "soffice", "unar", "7z")}


@pytest.fixture
def lab(data, monkeypatch):
    # В тестах уже действует внешняя изоляция. Подменяем только запуск процесса
    # и его устройства, все стадии bench и обе проверки файлов настоящие.
    def isolated(job, run):
        with monkeypatch.context() as local:
            local.setenv(config.DATA_DIR_ENV_VAR, str(run or data.folder / "check"))
            return worker.process(job)

    def request(self, req):
        body = json.loads(req.content)
        prompt = body["messages"][-1]["content"]
        data.requests.append(prompt)
        if "number" in body["response_format"]["json_schema"]["schema"]["properties"]:
            number, = body["response_format"]["json_schema"]["schema"]["properties"]["number"]["enum"]
            content = json.dumps({"number": number})
        elif data.outage:
            raise httpx.ConnectError("нет ответа")
        else:
            content = '{"items":[{"id":1,"category":"material"}]}'
        return httpx.Response(200, json={"model": body["model"],
            "usage": {"prompt_tokens": 100, "completion_tokens": 20,
                      "completion_tokens_details": {"reasoning_tokens": 0}},
            "choices": [{"message": {"content": content}, "finish_reason": "stop"}]})

    data.outage = False
    data.requests = []
    monkeypatch.setattr(runner, "launch", isolated)
    monkeypatch.setattr(worker._Pipe, "handle_request", request)
    monkeypatch.setattr(worker, "versions", lambda: _PROGRAMS.copy())
    monkeypatch.setattr(worker, "probe_ocr", lambda settings: None)
    monkeypatch.setattr(worker.TesseractOcr, "__init__", lambda self, settings: None)
    metadata = dict(runner.environment(), commit="a" * 40, dirty=False)
    monkeypatch.setattr(runner, "environment", lambda: metadata)
    return data


def run(data, names=("alpha",)):
    prepare(data.src, data.folder, list(names), count=len(names))
    before = snapshot(data.folder / "kit"), snapshot(data.src)
    result = runner.start(data.folder, "demo", count=len(names))
    assert before == (snapshot(data.folder / "kit"), snapshot(data.src))
    assert runner.summary(data.folder, result["id"]) == result
    return result


def output(data, report):
    return run_path(data.folder, report["id"]) / "data"


def test_clean_repeats_match_ordinary_bench(lab, monkeypatch):
    package(lab.src, "unused")
    wd = lab.src / "work/alpha"
    wd.mkdir(parents=True)
    (wd / "inventory.json").write_text(json.dumps({
        "tender": "alpha", "rules_version": RULES_VERSION, "created_at": "2026-01-01T00:00:00",
    }))
    for path in [wd / "edits.json", wd / "inventory.overrides.json", wd / "drawing_conflicts.json",
                 wd / "result.json", lab.src / "cache/llm/old.json", lab.src / "cache/ocr/old.json",
                 lab.src / "trash/old", lab.src / "bench.csv", lab.src / "queue/task"]:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('{"quantity":999}')
    before = snapshot(lab.src)
    first = run(lab)
    kit = snapshot(lab.folder / "kit")
    assert first["accepted"] and first["packages"][0]["ocr"] == "не требовалось"
    assert first["packages"][0]["model"] == "не требовалась"
    assert first["initial_cache"] == {}
    assert set((lab.folder / "kit/tenders").iterdir()) == {lab.folder / "kit/tenders/alpha"}
    assert (lab.folder / "kit/gold/alpha.json").stat().st_ino != lab.gold.stat().st_ino
    assert len(first["files"]) == 2
    assert load_inventory(output(lab, first) / "work/alpha/inventory.json").documents
    assert (output(lab, first) / "cache").exists() is False
    assert config.data_dir() == lab.src
    monkeypatch.setenv(config.DATA_DIR_ENV_VAR, str(lab.folder.parent / "absent"))
    second = runner.start(lab.folder, "demo", count=1)
    assert first["id"] != second["id"] and second["accepted"]
    assert before == snapshot(lab.src) and kit == snapshot(lab.folder / "kit")
    assert len(lab.requests) == 2
    shutil.copytree(lab.folder / "kit", config.data_dir())
    ordinary = bench.run_bench(["alpha"], no_llm=True)
    for report in (first, second):
        root = output(lab, report)
        for file in ("positions.json", "result.json"):
            assert files.read(root / "work/alpha" / file) == files.read(config.work_dir("alpha") / file)
        assert files.read(root / "bench" / report["bench_date"] / "alpha.json") == files.read(
            ordinary.report_dir / "alpha.json")


@pytest.mark.parametrize("names,count", [
    ([], 1), (["alpha", "alpha"], 2), (["unknown"], 1), (["alpha"], 8), ([""], 1),
    (["../alpha"], 1), (["/alpha"], 1), (["a/b"], 1), ([".."], 1), (["a\\b"], 1),
])
def test_reject_selection(data, names, count):
    with pytest.raises(ControlError):
        prepare(data.src, data.folder, names, count=count)
    assert not data.folder.exists()


@pytest.mark.parametrize("bad", ["raw", "empty", "missing", "broken", "no_items", "wrong", "origin"])
def test_reject_incomplete_package(data, bad):
    if bad in ("raw", "empty"):
        next(data.raw.iterdir()).unlink()
        if bad == "raw":
            data.raw.rmdir()
    elif bad == "missing":
        data.gold.unlink()
    elif bad == "broken":
        data.gold.write_text("{")
    else:
        change = {"no_items": {"positions": []}, "wrong": {"tender": "beta"},
                  "origin": {"origin": "pipeline"}}[bad]
        data.gold.write_text(json.dumps({**files.read(data.gold), **change}))
    with pytest.raises(ControlError):
        prepare(data.src, data.folder, ["alpha"], count=1)
    assert not data.folder.exists()


def test_explicit_cli_selection_preview_cancel_order(data, monkeypatch, capsys):
    for index in range(8):
        package(data.src, f"beta{index}")
    args = ["bench-control", "prepare", str(data.folder)]
    for choice in ("нет", "да"):
        replies = iter(["8 7 6 5 4 3 2 1", choice])
        monkeypatch.setattr("builtins.input", lambda _: next(replies))
        assert cli.main(args) == int(choice == "нет")
        assert ("Выбраны пакеты" in capsys.readouterr().out)
        assert data.folder.exists() == (choice == "да")
    assert load_kit(data.folder)["names"] == [f"beta{i}" for i in reversed(range(7))] + ["alpha"]


@pytest.mark.parametrize("case", ["same", "inside", "parent", "existing", "relative",
                                  "symlink", "raw_link", "dest_link", "hard_link", "gold_link"])
def test_unsafe_paths(data, case):
    dest = data.folder
    if case == "existing":
        dest.mkdir()
        (dest / "old").touch()
    if case == "symlink":
        (data.raw / "link").symlink_to(data.gold)
    if case == "raw_link":
        data.raw.rename(data.src / "elsewhere")
        data.raw.symlink_to(data.src / "elsewhere")
    if case == "dest_link":
        dest.symlink_to(data.src)
        dest = dest / "child"
    if case == "hard_link":
        (data.raw / "another").hardlink_to(next(data.raw.iterdir()))
    if case == "gold_link":
        (data.src / "alias").hardlink_to(data.gold)
    target = {"same": data.src, "inside": data.src / "child", "parent": data.src.parent,
              "relative": Path("relative")}.get(case, dest)
    with pytest.raises(ControlError):
        prepare(data.src, target, ["alpha"], count=1)
    if case == "existing":
        assert list(dest.iterdir()) == [dest / "old"]


@pytest.mark.parametrize("value", [None, "", " ", "/wrong", "relative"])
def test_worker_refuses_fallback(data, monkeypatch, value):
    if value is None:
        monkeypatch.delenv(config.DATA_DIR_ENV_VAR)
    else:
        monkeypatch.setenv(config.DATA_DIR_ENV_VAR, value)
    with pytest.raises(ControlError):
        worker.guard(data.src)


@pytest.mark.parametrize("failure", ["interrupted", "change", "add", "full", "corrupt"])
def test_copy_failure_never_ready(data, failure, monkeypatch):
    before = snapshot(data.src)
    copy = files._copy

    def faulty(src, dst, root):
        copy(src, dst, root)
        if failure == "interrupted":
            raise KeyboardInterrupt
        if failure == "change":
            next(data.raw.iterdir()).write_bytes(b"new")
        if failure == "add":
            (data.raw / "added.docx").touch()
        if failure == "corrupt":
            dst.write_bytes(b"broken")

    monkeypatch.setattr(files, "_copy", faulty)
    if failure == "full":
        monkeypatch.setattr(files.shutil, "disk_usage", lambda path: SimpleNamespace(free=1))
    with pytest.raises((ControlError, KeyboardInterrupt)):
        prepare(data.src, data.folder, ["alpha"], count=1)
    assert not (data.folder / "kit.json").exists()
    with pytest.raises(ControlError):
        load_kit(data.folder, 1)
    if failure not in ("change", "add"):
        assert before == snapshot(data.src)


@pytest.mark.parametrize("case", ["file", "extra", "symlink", "run", "reuse"])
def test_refuse_tampering_or_reuse(lab, case, monkeypatch):
    report = run(lab)
    kit = lab.folder / "kit"
    if case == "file":
        (kit / "gold/alpha.json").write_text("{}")
    if case == "extra":
        (kit / "work").mkdir()
    if case == "symlink":
        (kit / "bad").symlink_to(lab.src)
    if case == "run":
        (lab.folder / "runs").rename(lab.folder / "old")
        (lab.folder / "runs").symlink_to(lab.src)
    if case == "reuse":
        monkeypatch.setattr(runner, "uuid4", lambda: SimpleNamespace(hex=report["id"]))
    before = snapshot(lab.folder), snapshot(lab.src)
    with pytest.raises((ControlError, FileExistsError)):
        runner.start(lab.folder, "demo", count=1)
    assert before == (snapshot(lab.folder), snapshot(lab.src))


@pytest.mark.parametrize("ext", ["docx", "pdf", "zip"])
def test_broken_document_even_when_bench_completed(lab, ext):
    (lab.raw / f"extra.{ext}").write_bytes(b"broken")
    result = run(lab)
    assert result["packages"][0]["completed"]
    assert result["status"] == "ошибка" and result["packages"][0]["errors"]


@pytest.mark.parametrize("problem", ["package", "missing", "section", "incomplete", "page", "convert"])
def test_detect_partial_results(lab, monkeypatch, problem):
    package(lab.src, "beta")
    original = bench.run_bench
    extract = bench.run_extract

    def damaged(name, *args, **kwargs):
        if problem == "package" and name == "alpha":
            raise RuntimeError("ошибка")
        return extract(name, *args, **kwargs)

    def run_partial(*args, **kwargs):
        result = original(*args, **kwargs)
        report = result.report_dir / "alpha.json"
        if problem == "missing":
            report.unlink()
        if problem == "section":
            report.write_text('{"full":null}')
        if problem == "incomplete":
            result.rows.pop(0)
        if problem == "page":
            result.rows[0].extraction.warnings.append("стр. 2 — таблицы не разобраны, проверьте лист")
        return result

    if problem == "convert":
        (lab.raw / "образец.doc").write_bytes(b"broken")
        monkeypatch.setattr("tender.ingest.convert.find_soffice", lambda: None)
    monkeypatch.setattr(bench, "run_extract", damaged)
    monkeypatch.setattr(worker, "run_bench", run_partial)
    result = run(lab, ("alpha", "beta"))
    assert result["status"] == "ошибка"
    assert result["packages"][0]["errors"] and not result["packages"][1]["errors"]


def test_content_warning_needs_review_only(lab):
    (lab.raw / "чертёж.dwg").touch()
    report = run(lab)
    assert report["status"] == "проверить" and not report["accepted"]
    assert report["packages"][0]["warnings"] and not report["packages"][0]["errors"]


def test_model_outage_after_probe(lab):
    package(lab.src, "alpha", "Флубрикс")
    lab.outage = True
    report = run(lab)
    assert report["health"]["ready"] and report["status"] == "ошибка"
    assert report["packages"][0]["model"] == "ошибка"


def test_control_cache_is_copied_after_fresh_probe(lab):
    package(lab.src, "alpha", "Флубрикс")
    first = run(lab)
    assert first["accepted"] and first["packages"][0]["llm_calls"]
    prior = output(lab, first)
    before = snapshot(prior)
    lab.requests.clear()
    second = runner.start(lab.folder, "demo", first["id"], count=1)
    assert second["accepted"] and second["packages"][0]["model"] == "только кэш"
    assert second["packages"][0]["cache_hits"] and len(lab.requests) == 1
    assert before == snapshot(prior)
    key = next(iter(first["cache"]))
    assert not (prior / "cache" / key).samefile(output(lab, second) / "cache" / key)
    (prior / "cache" / key).write_bytes(b"changed")
    with pytest.raises(ControlError):
        runner.start(lab.folder, "demo", first["id"], count=1)


@pytest.mark.parametrize("failure", ["ocr", "model", "interrupt"])
def test_preflight_or_interrupt(lab, monkeypatch, failure):
    def fail(*args):
        raise RuntimeError("сбой")

    if failure == "model":
        monkeypatch.setattr(worker._Pipe, "handle_request", fail)
    elif failure == "ocr":
        monkeypatch.setattr(worker, "probe_ocr", fail)
    else:
        def stop(*args, **kwargs):
            raise KeyboardInterrupt
        monkeypatch.setattr(bench, "run_assemble", stop)
    report = run(lab)
    assert report["status"] == "ошибка" and not report["accepted"]
    if failure != "interrupt":
        assert not report["health"]["ready"]
        assert not (output(lab, report) / "work").exists()


def test_ocr_outage_on_scan(lab, monkeypatch):
    make_scan_pdf(lab.raw / "ВОР.pdf", Image.new("RGB", (300, 400), "white"))

    def fail(*args):
        raise RuntimeError("распознавание прервано")

    monkeypatch.setattr(worker.CachedOcr, "page", fail)
    report = run(lab)
    assert report["health"]["ready"] and report["status"] == "ошибка"
    assert report["packages"][0]["ocr"] == "ошибка"


def test_only_selected_local_model(monkeypatch):
    with pytest.raises(ControlError):
        runner.parameters("auto")
    monkeypatch.setenv(config.LLM_BASE_ENV_VAR, "иной сервер")
    with pytest.raises(ControlError):
        runner.parameters("demo")
    with launch.local_model() as client:
        assert client.base_url.host != "localhost" and not client.follow_redirects
        with pytest.raises(ControlError):
            launch._answer(client, {"model": "other"}, "demo")
    command = launch.command(None)
    assert "--unshare-all" in command and "--share-net" not in command and "--bind" not in command


def test_real_protocol_fields_and_anonymous_summary(data, monkeypatch, capsys):
    monkeypatch.setattr(runner, "launch", lambda job, run: {"health": {
        "ready": False, "model": "недоступна", "ocr": "доступно", "programs": _PROGRAMS.copy(), "probe_calls": 1,
    }})
    prepare(data.src, data.folder, ["alpha"], count=1)
    assert not runner.check(data.folder, "demo", count=1)["health"]["ready"]
    report = runner.start(data.folder, "demo", count=1)
    assert len(report["commit"]) == 40 and len(report["uv_lock"]) == 64
    assert report["libraries"]["pydantic"] and report["rules_version"] == RULES_VERSION
    assert report["started"] <= report["finished"] and not report["accepted"]
    assert config.DEFAULT_LLM_BASE not in json.dumps(report)
    assert cli.main(["bench-control", "summary", str(data.folder), report["id"]]) == 1
    message = capsys.readouterr().out
    assert "alpha" not in message and "недоступна" in message


def test_ready_marker_missing_after_partial_copy(lab, monkeypatch):
    prepare(lab.src, lab.folder, ["alpha"], count=1)
    original = snapshot(lab.src), snapshot(lab.folder / "kit")

    def full(*args):
        raise OSError("нет места")

    monkeypatch.setattr(files, "_copy", full)
    report = runner.start(lab.folder, "demo", count=1)
    assert not report["accepted"] and not lab.requests
    assert original == (snapshot(lab.src), snapshot(lab.folder / "kit"))


def test_reject_dirty_raw_and_old_work(data, monkeypatch):
    (data.raw / "edits.json").write_text("{}")
    with pytest.raises(ControlError):
        prepare(data.src, data.folder, ["alpha"], count=1)
    dest = data.folder / "runs" / ("b" * 32) / "data"
    (dest / "work").mkdir(parents=True)
    monkeypatch.setenv(config.DATA_DIR_ENV_VAR, str(dest))
    with pytest.raises(ControlError):
        worker.guard(dest)


def test_each_ocr_language_must_work(monkeypatch):
    calls = []

    class Engine:
        def __init__(self, settings):
            calls.append(settings.lang)

        def recognize(self, image):
            return SimpleNamespace(text="358" if len(calls) == 1 else "")

    monkeypatch.setattr(worker, "TesseractOcr", Engine)
    with pytest.raises(ControlError):
        worker.probe_ocr(config.OcrSettings())
    assert calls == ["rus", "eng"]


def test_model_answer_identity_and_transport(monkeypatch):
    from tender.llm.client import request_body

    def response(request):
        assert request.url.path.endswith("/chat/completions")
        return httpx.Response(200, json={"model": "demo", "choices": [
            {"message": {"content": "{}", "reasoning_content": "private"}, "finish_reason": "stop"}]})

    with httpx.Client(base_url=config.DEFAULT_LLM_BASE, transport=httpx.MockTransport(response)) as client:
        body = request_body("demo", "system", "user", {})
        result = launch._answer(client, body, "demo")
        assert result["status"] == 200 and "private" not in str(result)
        assert not launch._answer(client, dict(body, model="wrong"), "wrong")["status"]


def test_ocr_cache_reused_without_new_recognition(lab, monkeypatch):
    from tender.pdf.ocr import OcrPage

    make_scan_pdf(lab.raw / "ВОР.pdf", Image.new("RGB", (120, 160), "white"))
    calls = []

    def recognize(*args):
        calls.append(True)
        return OcrPage(text="| Наименование | Количество |\n|---|---|\n| Провод | 12 |",
                       engine="tesseract")

    monkeypatch.setattr(worker.TesseractOcr, "recognize", recognize)
    report = run(lab)
    assert calls == [True] and not report["packages"][0]["errors"]
    other = runner.start(lab.folder, "demo", report["id"], count=1)
    assert calls == [True] and other["packages"][0]["ocr"] == "только кэш"
    assert other["packages"][0]["ocr_cache_hits"] == 1


@pytest.mark.parametrize("change", ["gold", "restore", "transient", "raw", "missing", "added", "extracted"])
def test_actual_inputs_changed_during_bench(lab, monkeypatch, change):
    package(lab.src, "beta")
    original = bench.run_extract
    saved = None

    def change_next(name, *args, **kwargs):
        nonlocal saved
        root = config.data_dir()
        gold = root / "gold/beta.json"
        doc = root / "tenders/beta/raw/Техническая часть.docx"
        if name == "alpha":
            if change in {"gold", "restore"}:
                saved = gold.read_bytes()
                value = files.read(gold)
                value["positions"][0]["quantity"] = 654
                gold.write_text(json.dumps(value))
            elif change == "transient":
                original_bytes = gold.read_bytes()
                gold.write_bytes(b"changed")
                gold.write_bytes(original_bytes)
            elif change == "extracted":
                result = original(name, *args, **kwargs)
                (config.work_dir(name) / "files" / doc.name).write_bytes(b"changed")
                return result
            elif change == "raw":
                (root / "tenders/alpha/raw/Техническая часть.docx").write_bytes(b"change")
            elif change == "missing":
                doc.unlink()
            else:
                (doc.parent / "extra.docx").touch()
        return original(name, *args, **kwargs)

    def restore_after_use(*args, **kwargs):
        result = original_bench(*args, **kwargs)
        if change == "restore":
            (config.data_dir() / "gold/beta.json").write_bytes(saved)
        return result

    original_bench = worker.run_bench
    monkeypatch.setattr(bench, "run_extract", change_next)
    monkeypatch.setattr(worker, "run_bench", restore_after_use)
    report = run(lab, ("alpha", "beta"))
    assert not report["accepted"] and report["status"] == "ошибка"
    assert "вход" in str(report["errors"] + report["packages"]).lower()
    if change in {"gold", "restore"}:
        assert "Подмена входного эталона" in str(report["packages"][1]["errors"])
        assert not report["packages"][1]["completed"]


def _archive(entries):
    import io
    import zipfile

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for key, body in entries:
            if key in archive.namelist():
                with pytest.warns(UserWarning, match="Duplicate name"):
                    archive.writestr(key, body)
            else:
                archive.writestr(key, body)
    return buffer.getvalue()


@pytest.mark.parametrize("case", ["same", "slash", "unicode", "nested", "long", "folders", "valid", "service"])
def test_zip_destinations(lab, case):
    raw = next(lab.raw.iterdir())
    doc = raw.read_bytes()
    a, b = {
        "slash": ("a\\b.docx", "a/b.docx"),
        "unicode": ("#U0422.docx", "Т.docx"),
        "folders": ("a/x.docx", "b/x.docx"),
        "valid": ("one.docx", "two.docx"),
        "service": ("~$draft.docx", "~$draft.docx"),
        "long": ("я" * 170 + ".docx", ""),
    }.get(case, ("x.docx", "x.docx"))
    if case == "long":
        from tender.ingest.names import shorten_name
        b = shorten_name(a)
    good = case in ("folders", "valid", "service")
    packed = _archive([(a, doc if good else b"broken"), (b, doc)])
    if case == "nested":
        packed = _archive([("nested.zip", packed)])
    (lab.raw / "demo.zip").write_bytes(packed)
    report = run(lab)
    if good:
        assert report["accepted"]
    else:
        assert report["status"] == "ошибка"
        assert "совпад" in str(report["packages"][0]["errors"]).lower()


@pytest.mark.parametrize("damage", ["empty", "unfinished", "duplicate", "wrong", "errors", "denied",
                                    "dirty", "types", "health", "time", "field", "client"])
def test_reject_inconsistent_protocol_and_cache(lab, damage, capsys):
    package(lab.src, "beta")
    value = run(lab, ("alpha", "beta"))
    assert value["accepted"]
    path = output(lab, value).parent / "run.json"
    if damage == "empty":
        value["packages"] = []
    elif damage == "unfinished":
        value["finished"] = None
    elif damage == "duplicate":
        value["packages"][1]["name"] = "alpha"
    elif damage == "wrong":
        value["packages"][1]["name"] = "other"
    elif damage == "errors":
        value["packages"][0]["errors"].append("сбой")
    elif damage == "denied":
        value["accepted"] = False
    elif damage == "dirty":
        value["dirty"] = True
    elif damage == "types":
        value["packages"][1]["completed"] = 1
    elif damage == "health":
        value["health"]["ready"] = False
    elif damage == "time":
        value["finished"] = "2000-01-01T00:00:00+00:00"
    elif damage == "field":
        del value["commit"]
    else:
        value["packages"][1]["ocr"] = "ошибка"
    path.write_text(json.dumps(value))
    before = snapshot(lab.folder)
    with pytest.raises(ControlError):
        runner.summary(lab.folder, value["id"])
    with pytest.raises(ControlError):
        runner.start(lab.folder, "demo", value["id"], count=2)
    assert cli.main(["bench-control", "summary", str(lab.folder), value["id"]]) == 1
    assert "Допуск к приёмке — да" not in capsys.readouterr().out
    assert snapshot(lab.folder) == before


def test_empty_ocr_answer_needs_review(lab, monkeypatch):
    from tender.pdf.ocr import OcrPage

    make_scan_pdf(lab.raw / "ВОР.pdf", Image.new("RGB", (150, 200), "white"))
    monkeypatch.setattr(worker.TesseractOcr, "recognize", lambda *args: OcrPage(engine="tesseract"))
    report = run(lab)
    assert report["status"] == "проверить"
    package_result = report["packages"][0]
    assert package_result["ocr"] == "выполнено" and package_result["warnings"]
    assert not package_result["errors"]


@pytest.mark.parametrize("name", ["ошибка OCR.dwg", "стр. 2 — ошибка OCR (пример).dwg"])
def test_warning_phrase_in_name_is_not_an_error(lab, name):
    (lab.raw / name).touch()
    report = run(lab)
    assert report["status"] == "проверить"
    assert report["packages"][0]["ocr"] == "не требовалось"


@pytest.mark.parametrize("operation", ["prepare", "run"])
def test_parent_replaced_before_mkdir(lab, monkeypatch, operation):
    before = snapshot(lab.src)
    if operation == "prepare":
        parent = lab.folder.parent / "target"
        parent.mkdir()
        lab.folder = parent / "series"
    else:
        prepare(lab.src, lab.folder, ["alpha"], count=1)
        parent = lab.folder / "runs"
    original = files.space

    def swap(*args, **kwargs):
        original(*args, **kwargs)
        parent.rename(parent.with_name("moved"))
        parent.symlink_to(lab.src)

    monkeypatch.setattr(files if operation == "prepare" else runner, "space", swap)
    with pytest.raises((ControlError, OSError)):
        if operation == "prepare":
            prepare(lab.src, lab.folder, ["alpha"], count=1)
        else:
            runner.start(lab.folder, "demo", count=1)
    assert snapshot(lab.src) == before


def test_source_under_worker_mount(data, monkeypatch):
    project = data.src.parent / "project"
    project.mkdir()
    data.src.rename(project / "src")
    monkeypatch.setattr(files, "PROJECT", project)
    monkeypatch.setattr(launch, "PROJECT", project)
    with pytest.raises(ControlError):
        prepare(project / "src", data.folder, ["alpha"], count=1)
    assert not data.folder.exists()


def test_parent_replaced_during_run_creation(lab, monkeypatch):
    prepare(lab.src, lab.folder, ["alpha"], count=1)
    before = snapshot(lab.src)
    original = runner.environment

    def swap():
        runs = lab.folder / "runs"
        if not runs.is_symlink():
            runs.rename(lab.folder / "kept")
            runs.symlink_to(lab.src)
        return original()

    monkeypatch.setattr(runner, "environment", swap)
    with pytest.raises((ControlError, OSError)):
        runner.start(lab.folder, "demo", count=1)
    assert snapshot(lab.src) == before
    assert not list((lab.folder / "kept").iterdir())


def test_protocol_publish_does_not_follow_changed_parent(data, monkeypatch):
    import os

    data.folder.mkdir()
    original = os.replace
    before = snapshot(data.src)

    def redirect(*args, **kwargs):
        data.folder.rename(data.folder.with_name("saved"))
        data.folder.symlink_to(data.src)
        return original(*args, **kwargs)

    monkeypatch.setattr(os, "replace", redirect)
    with files.directory(data.folder) as root:
        files.publish(root, "run.json", {"kind": "test"})
    assert snapshot(data.src) == before
    assert files.read(data.folder.with_name("saved") / "run.json") == {"kind": "test"}


@pytest.mark.parametrize("kind", ["parent", "alias", "after"])
def test_protected_source_and_resolved_mounts(data, monkeypatch, kind):
    project = data.src / "nested" if kind == "parent" else data.src.parent / "tools"
    project.mkdir()
    if kind == "after":
        prepare(data.src, data.folder, ["alpha"], count=1)
    if kind != "parent":
        (project / ".venv").symlink_to(data.src)
    monkeypatch.setattr(files, "PROJECT", project)
    with pytest.raises(ControlError):
        if kind == "after":
            runner.start(data.folder, "demo", count=1)
        else:
            prepare(data.src, data.folder, ["alpha"], count=1)


def test_valid_unfinished_protocol(lab, monkeypatch):
    prepare(lab.src, lab.folder, ["alpha"], count=1)
    original = runner.publish

    def stop(parent, name, value):
        original(parent, name, value)
        raise KeyboardInterrupt

    monkeypatch.setattr(runner, "publish", stop)
    with pytest.raises(KeyboardInterrupt):
        runner.start(lab.folder, "demo", count=1)
    root, = (lab.folder / "runs").iterdir()
    report = runner.summary(lab.folder, root.name)
    assert report["status"] == "не завершён" and not report["accepted"]
    with pytest.raises(ControlError):
        runner.start(lab.folder, "demo", root.name, count=1)


@pytest.mark.parametrize("kind", ["silent", "partial", "progress", "ok", "interrupt", "exit"])
def test_process_lifetime(data, monkeypatch, kind):
    import os
    import subprocess
    import sys

    child_file = data.src.parent / "pid"
    script = f"""
import os, sys, time
from pathlib import Path
Path({str(child_file)!r}).write_text(str(os.getpid()))
sys.stdin.readline()
"""
    if kind == "progress":
        script += 'for i in range(8):\n    print(\'{"progress":true}\', flush=True)\n    time.sleep(0.1)\n'
    if kind == "partial":
        script += 'print(\'{"progress":true}\', flush=True)\nprint("{", end="", flush=True)\n'
    if kind in {"ok", "progress", "exit"}:
        script += 'print(\'{"result":{"done":true}}\', flush=True)\n'
    if kind not in {"ok", "progress"}:
        script += "time.sleep(10)\n"
    monkeypatch.setattr(launch, "command", lambda *_: [sys.executable, "-B", "-c", script])
    job = dict(_source=data.src, _folder=data.folder, _timeout=0.5)
    if kind == "interrupt":
        def stop(child, *args):
            child_file.write_text(str(child.pid))
            raise KeyboardInterrupt
        monkeypatch.setattr(launch, "_exchange", stop)
    outside = subprocess.Popen([sys.executable, "-B", "-c", "import time; time.sleep(10)"])
    try:
        if kind in ("progress", "ok"):
            assert launch.launch(job, None) == {"done": True}
        elif kind == "interrupt":
            with pytest.raises(KeyboardInterrupt):
                launch.launch(job, None)
        else:
            with pytest.raises(ControlError, match="прогресса|завис"):
                launch.launch(job, None)
        assert outside.poll() is None
        with pytest.raises(ProcessLookupError):
            os.kill(int(child_file.read_text()), 0)
    finally:
        outside.terminate()
        outside.wait()


def test_timeout_saved_and_group_stopped(data, monkeypatch):
    import fcntl
    import sys
    import time

    lock = data.src.parent / "child-lock"
    nested = f"import time, fcntl; f=open({str(lock)!r}, 'w'); fcntl.flock(f, 2); time.sleep(10)"
    script = f"import subprocess, sys, time; subprocess.Popen([sys.executable, '-c', {nested!r}]); time.sleep(10)"
    monkeypatch.setattr(launch, "command", lambda *_: [sys.executable, "-B", "-c", script])
    prepare(data.src, data.folder, ["alpha"], count=1)
    report = runner.start(data.folder, "demo", count=1, idle_timeout=0.6)
    assert "Нет прогресса" in report["errors"][0] and not report["accepted"]
    assert runner.summary(data.folder, report["id"])["status"] == "ошибка"
    with lock.open() as stream:
        for _ in range(30):
            try:
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                time.sleep(0.02)
        else:
            pytest.fail("Вложенный процесс не остановлен")


@pytest.mark.parametrize("extension", ["7z", "rar"])
def test_unverified_external_archive_needs_review(lab, monkeypatch, extension):
    (lab.raw / f"one.{extension}").write_bytes(b"archive")
    monkeypatch.setattr("tender.ingest.unpack._unpack_external", lambda *args: (0, []))
    report = run(lab)
    assert report["status"] == "проверить"
    assert "полнота внешней распаковки" in str(report["packages"][0]["warnings"])


def test_page_open_failure_is_technical(lab, monkeypatch):
    from tender.pdf import ocr

    make_scan_pdf(lab.raw / "ВОР.pdf", Image.new("RGB", (140, 180), "white"))

    def unavailable(*args):
        raise OSError("страницу не открыть")

    monkeypatch.setattr(ocr, "render_page", unavailable)
    report = run(lab)
    assert report["status"] == "ошибка"
    assert "страницу не открыть" in str(report["packages"][0]["errors"])


@pytest.mark.parametrize("case", ["archive", "two_sources", "safe", "safe_archive"])
def test_conversion_destinations(lab, monkeypatch, case):
    from tender.ingest import convert

    original = next(lab.raw.iterdir()).read_bytes()
    entries = [("Документ.docx", original), ("Документ.rtf", b"sample")]
    if case == "archive":
        entries.append(("Документ__converted.docx", original))
    if case == "two_sources":
        entries.append(("Документ.odt", b"other"))
    if case in ("archive", "safe_archive"):
        (lab.raw / "input.zip").write_bytes(_archive(entries))
    else:
        for key, body in entries:
            (lab.raw / key).write_bytes(body)

    # Подменён только внешний процесс. Выбор выходного пути выполняет convert_file.
    def office(command, **kwargs):
        out = Path(command[command.index("--outdir") + 1])
        doc = Document()
        doc.add_paragraph(Path(command[-1]).suffix)
        doc.save(out / "Документ.docx")
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(convert, "find_soffice", lambda: "office")
    monkeypatch.setattr(convert, "subprocess", SimpleNamespace(run=office))
    report = run(lab)
    errors = str(report["packages"][0]["errors"])
    if case.startswith("safe"):
        assert report["accepted"], errors
    else:
        assert report["status"] == "ошибка" and "конвертац" in errors
        if case == "archive":
            assert "SHA-256" in errors or "размер вложения" in errors
        assert cli.main(["bench-control", "summary", str(lab.folder), report["id"]]) == 1


@pytest.mark.parametrize("damage", ["hit", "calls", "temperature", "programs", "library",
                                     "timeout", "dpi", "probe", "orphan"])
def test_impossible_usage_and_environment(lab, damage):
    report = run(lab)
    assert report["accepted"] and not report["cache"] and not report["initial_cache"]
    if damage == "hit":
        report["packages"][0].update(model="только кэш", cache_hits=1)
    elif damage == "calls":
        report["packages"][0].update(model="отвечает", llm_calls=1)
    elif damage == "temperature":
        report["temperature"] = 42
    elif damage == "programs":
        report["health"]["programs"] = {}
    elif damage == "library":
        report["libraries"].pop("openpyxl")
    elif damage == "timeout":
        report["model"]["timeout"] += 1
    elif damage == "dpi":
        report["ocr"]["dpi"] += 1
    elif damage == "probe":
        report["health"]["probe_calls"] = 0
    else:
        report["cache"]["llm/" + "c" * 64 + ".json"] = {"sha256": "a" * 64, "bytes": 3}
    path = output(lab, report).parent / "run.json"
    path.write_text(json.dumps(report))
    assert cli.main(["bench-control", "summary", str(lab.folder), report["id"]]) == 1
    with pytest.raises(ControlError):
        runner.start(lab.folder, "demo", report["id"], count=1)


def test_same_run_cache_hit_requires_prior_answer(lab):
    for name in ("alpha", "beta"):
        package(lab.src, name, "Флубрикс")
    report = run(lab, ("alpha", "beta"))
    first, second = report["packages"]
    assert report["accepted"] and first["llm_calls"] and second["model"] == "только кэш"
    path = output(lab, report).parent / "run.json"
    first.update(model="только кэш", llm_calls=0, cache_hits=1)
    second.update(model="отвечает", llm_calls=1, cache_hits=0)
    path.write_text(json.dumps(report))
    with pytest.raises(ControlError):
        runner.summary(lab.folder, report["id"])


def test_cache_hits_match_model_log(lab):
    package(lab.src, "alpha", "Флубрикс")
    first = run(lab)
    report = runner.start(lab.folder, "demo", first["id"], count=1)
    root = output(lab, report)
    assert report["accepted"] and report["initial_cache"] == report["cache"]
    journal = root / "work/alpha/logs/llm.jsonl"
    journal.write_text(journal.read_text() * 2)
    with pytest.raises(ControlError):
        runner.summary(lab.folder, report["id"])
    with pytest.raises(ControlError):
        runner.start(lab.folder, "demo", report["id"], count=1)


def test_seed_must_be_preserved_in_final_cache(lab):
    package(lab.src, "alpha", "Флубрикс")
    first = run(lab)
    report = runner.start(lab.folder, "demo", first["id"], count=1)
    key = next(iter(report["initial_cache"]))
    report["initial_cache"][key]["sha256"] = "f" * 64
    (output(lab, report).parent / "run.json").write_text(json.dumps(report))
    with pytest.raises(ControlError):
        runner.summary(lab.folder, report["id"])


@pytest.mark.parametrize("recovered", [True, False])
def test_rar_fallback_audit(lab, monkeypatch, recovered):
    from tender.ingest import unpack

    (lab.raw / "one.rar").write_bytes(b"archive")
    doc = next(lab.raw.glob("*.docx")).read_bytes()
    original = unpack.shutil.which

    def listing(tool, *args):
        if tool == "unrar" or not recovered:
            raise unpack.AttemptError("не удалось разобрать архив")
        return [unpack.Entry("вложение.docx", len(doc), None)]

    def data(*args):
        yield doc

    monkeypatch.setattr(unpack.shutil, "which", lambda name: name if name in (
        "unrar", "unar", "lsar", "7z") else original(name))
    monkeypatch.setattr(unpack, "entries", listing)
    monkeypatch.setattr(unpack, "output", data)
    report = run(lab)
    package = report["packages"][0]
    assert not report["accepted"]
    if recovered:
        assert report["status"] == "проверить" and not package["errors"]
        assert "unar (резерв" in str(package["warnings"])
        assert "полнота внешней распаковки" in str(package["warnings"])
    else:
        assert report["status"] == "ошибка"
        assert "архив не распакован" in str(package["errors"])


def test_lsar_has_only_synthetic_user_in_sandbox():
    import os
    from contextlib import ExitStack

    with ExitStack() as stack:
        fd = launch._sandbox_user(stack)
        args = launch.command(None, user_fd=fd)
        i = args.index("/etc/passwd")
        assert args[i-2:i] == ["--ro-bind-data", str(fd)]
        assert args.count("/etc/passwd") == 1
        assert os.read(fd, 4096).decode() == (
            f"worker:x:{os.getuid()}:{os.getgid()}::/tmp/home:/bin/false\n"
        )


def test_partial_docx_grid_failure_blocks_control(lab):
    """Позиция извлечена, но колонки другой строки повреждены."""
    path = lab.raw / "Техническая часть.docx"
    doc = Document(path)
    row = doc.tables[0].add_row()
    row.cells[1].text = "Пластина"
    row.cells[3].text = "42"
    row._tr.tc_lst[1].get_or_add_tcPr().get_or_add_gridSpan().val = 0
    doc.save(path)
    result = run(lab)
    package_result = result["packages"][0]
    assert package_result["completed"]
    assert not result["accepted"] and result["status"] == "ошибка"
    assert any("не удалось прочитать: DOCX, таблица 1, строка 3" in e for e in package_result["errors"])
    items = output(lab, result) / "work/alpha/positions.json"
    assert len(json.loads(items.read_text())["positions"]) == 1


def _word_result(lab, doc, *, estimate=False):
    filename = "Локальная смета.docx" if estimate else "Техническая часть.docx"
    doc.save(lab.raw / filename)
    result = run(lab)
    package_result, = result["packages"]
    assert package_result["completed"] and result["accepted"] == (result["status"] == "успех")
    work = output(lab, result) / "work/alpha"
    if estimate:
        items = json.loads((work / "works.json").read_text())
    else:
        items = json.loads((work / "positions.json").read_text())["positions"]
    values = [(p["name"], p["unit"], p["quantity"]) for p in items]
    return values, result["status"], package_result["warnings"], package_result["errors"]


def test_word_amount_inside_horizontal_span(lab):
    doc = Document()
    table = word_table(
        doc, ("№", "Наименование", "Ед. изм.", "", "Количество", "Цена"),
        ("1", "Кольцо", "шт", "8", "", "90"),
    )
    table.cell(1, 3).merge(table.cell(1, 4))
    assert _word_result(lab, doc) == ([("Кольцо", "шт", 8)], "успех", [], [])


def test_word_price_never_shifts_into_quantity(lab):
    doc = Document()
    table = word_table(
        doc, ("№", "Наименование", "Ед. изм.", "Количество", "Цена", "Примечание", ""),
        ("", "Крышка", "шт", "13", "520", "", ""),
    )
    table.cell(0, 5).merge(table.cell(0, 6))
    table.cell(1, 0).merge(table.cell(1, 1))
    assert _word_result(lab, doc) == ([("Крышка", "шт", 13)], "успех", [], [])


_WORD_ESTIMATE = ("№", "Обоснование", "Наименование работ и затрат", "Ед. изм.", "Количество")
_RATE = "ГЭСН01-01-001-01"


@pytest.mark.parametrize("missing", ["price", "quantity", "marked_price", "broken_span"])
def test_word_estimate_short_row_keeps_header(lab, missing):
    doc = Document()
    table = word_table(
        doc, (*_WORD_ESTIMATE, "Цена"),
        ("1", _RATE, "Окраска стен", "м2", "3", "40"),
        ("2", _RATE, "Окраска пола", "м2", "6", ""),
        ("3", _RATE, "Окраска потолка", "м2", "9", "70"),
    )
    row = table.rows[2]._tr
    if missing == "broken_span":
        row.tc_lst[2].get_or_add_tcPr().get_or_add_gridSpan().val = 0
    elif missing == "quantity":
        # Осталась цена 6. XML совпадает со случаем, когда осталось количество 6.
        table.cell(2, 5).text = "6"
        row.remove(row.tc_lst[4])
    else:
        row.remove(row.tc_lst[-1])
        if missing == "marked_price":
            from docx.oxml import OxmlElement
            from docx.oxml.ns import qn
            after = OxmlElement("w:gridAfter")
            after.set(qn("w:val"), "1")
            row.get_or_add_trPr().append(after)
    values, status, warnings, errors = _word_result(lab, doc, estimate=True)
    expected = [("Окраска стен", "м2", 3), ("Окраска потолка", "м2", 9)]
    if missing == "broken_span":
        assert status == "ошибка" and any("строка 3" in e for e in errors)
    elif missing == "marked_price":
        expected.insert(1, ("Окраска пола", "м2", 6))
        assert status == "успех" and not warnings and not errors
    else:
        expected.insert(1, ("Окраска пола", "м2", None))
        assert status == "проверить" and not errors
        assert any("строка 3" in w and "смещение граф" in w for w in warnings)
    assert values == expected


def test_word_conflicting_vertical_amount(lab):
    doc = Document()
    table = word_table(
        doc, ("№", "Наименование", "Ед. изм.", "Количество"),
        ("1", "Кольцо", "шт", "8"), ("2", "Крышка", "шт", "999"),
    )
    table.rows[1]._tr.tc_lst[3].vMerge = "restart"
    table.rows[2]._tr.tc_lst[3].vMerge = "continue"
    values, status, warnings, errors = _word_result(lab, doc)
    assert values == [("Кольцо", "шт", 8), ("Крышка", "шт", None)]
    assert status == "проверить" and not errors
    assert any("строка 3" in w and "999" in w and "8" in w for w in warnings)


def test_word_estimate_merged_total_is_not_per_unit(lab):
    doc = Document()
    table = word_table(
        doc, (*_WORD_ESTIMATE, "", "Цена"),
        ("", "", "", "", "на единицу", "всего", ""),
        ("1", _RATE, "Окраска стен", "м2", "2", "18", "30"),
        ("2", _RATE, "Окраска пола", "м2", "4", "", "50"),
    )
    table.cell(2, 5).merge(table.cell(3, 5))
    values, status, warnings, errors = _word_result(lab, doc, estimate=True)
    assert values == [("Окраска стен", "м2", 18), ("Окраска пола", "м2", None)]
    assert status == "проверить" and not errors
    assert any("строка 4" in w and "количество" in w for w in warnings)


def test_word_recovered_grid_needs_review_not_failure(lab):
    values, status, warnings, errors = _word_result(lab, unmatched_merge_doc())
    assert values == [
        ("Лента", "м", 4), ("Кнопка", "шт", 12), ("Провод", "м", 7), ("Труба", "м", 9),
    ]
    assert status == "проверить" and not errors
    assert any("строка 3, графа 7" in w and "объединен" in w for w in warnings)
    assert not any("нет технической части" in w for w in warnings)


def test_word_estimate_missing_unit_does_not_turn_price_into_quantity(lab):
    doc = Document()
    table = word_table(
        doc, (*_WORD_ESTIMATE, "Цена"),
        ("1", _RATE, "Окраска стен", "м2", "3", "40"),
        ("2", _RATE, "Монтаж панели", "шт", "6", "720"),
        ("3", _RATE, "Окраска потолка", "м2", "9", "70"),
    )
    row = table.rows[2]._tr
    row.remove(row.tc_lst[3])
    values, status, warnings, errors = _word_result(lab, doc, estimate=True)
    assert values == [
        ("Окраска стен", "м2", 3), ("Монтаж панели", None, None), ("Окраска потолка", "м2", 9),
    ]
    assert status == "проверить" and not errors
    assert any("строка 3" in w and "смещение граф" in w for w in warnings)


@pytest.mark.parametrize(
    ("amounts", "short", "expected"),
    [
        (["6"], {0}, None),
        (["0"], set(), 0),
        (["1,25", "2"], set(), 3.25),
        (["6", "2"], {0, 1}, None),
        (["6", "2"], {0}, None),
        (["6", "2"], {1}, None),
        (["6", ""], set(), None),
        (["", ""], set(), None),
        (["", "6"], set(), None),
    ],
)
@pytest.mark.parametrize("numbered", [True, False])
def test_estimate_machine_hours_through_excel(lab, amounts, short, expected, numbered):
    from openpyxl import load_workbook
    from tender.schema import Category, load_positions

    doc = Document()
    name = "Подъёмник мачтовый"
    rows = [(str(i) if numbered else "", "91.01.01-001", name, "маш.-ч", value, "720")
            for i, value in enumerate(amounts, 1)]
    table = word_table(doc, (*_WORD_ESTIMATE, "Цена"), *rows)
    for index in short:
        row = table.rows[index + 1]._tr
        row.remove(row.tc_lst[-1])
    filename = "Локальная смета.docx"
    doc.save(lab.raw / filename)
    result = run(lab)
    package_result, = result["packages"]
    assert result["status"] == ("проверить" if expected is None else "успех")
    assert result["accepted"] == (expected is not None)
    if expected is None:
        assert any("итог неизвестен" in w for w in package_result["warnings"])
    if short:
        assert any("смещение граф" in warning for warning in package_result["warnings"])
    work = output(lab, result) / "work/alpha"
    machine, = json.loads((work / "machines.json").read_text())
    assert (machine["name"], machine["unit"], machine["quantity"]) == (name, "маш.-ч", expected)
    assert (machine["file"], machine["table"], machine["row"]) == (filename, 1, 2)
    assert f"маш.-ч | {amounts[0]}" in machine["snippet"]
    positions = load_positions(work / "result.json").positions
    item, = [p for p in positions if p.category == Category.MACHINE]
    assert (item.name, item.quantity) == (name, expected)
    if expected is None:
        assert [(s.file, s.table, s.row) for s in item.sources] == [
            (filename, 1, i + 2) for i in range(len(amounts))
        ]
        assert len(machine["extra_sources"]) == len(rows) - 1
        for index, (source, row) in enumerate(zip(item.sources, rows, strict=True)):
            cells = row[:-1] if index in short else row
            assert source.snippet == " | ".join(filter(None, cells))
    book = load_workbook(work / "result.xlsx", data_only=True)
    try:
        sheet = book["Машины"]
        assert sheet.max_row == 2 and sheet["A2"].value == name
        assert sheet["C2"].value == expected
    finally:
        book.close()


def test_word_sdt_is_read_without_control_error(lab):
    from record_helpers import controlled_word_doc

    assert _word_result(lab, controlled_word_doc()) == (
        [("Ролик", "шт", 7), ("Лента", "м", 11)], "успех", [], [],
    )


@pytest.mark.parametrize("choice", ["  ", "1 01", "0", "-1", "2", "1 x"])
def test_invalid_cli_choice(data, monkeypatch, capsys, choice):
    replies = iter([choice, "да"])
    monkeypatch.setattr("builtins.input", lambda _: next(replies))
    assert cli.main(["bench-control", "prepare", str(data.folder)]) == 1
    assert "Выбраны пакеты" not in capsys.readouterr().out
    assert not data.folder.exists()


@pytest.mark.parametrize("change", ["missing", "extra", "duplicate", "shorter", "content"])
def test_changed_flexible_kit(lab, change):
    package(lab.src, "beta")
    prepare(lab.src, lab.folder, ["alpha", "beta"])
    kit = lab.folder / "kit"
    if change == "missing":
        shutil.rmtree(kit / "tenders/beta")
    elif change == "extra":
        package(kit, "gamma")
    elif change == "content":
        next((kit / "tenders/beta/raw").iterdir()).write_bytes(b"changed")
    else:
        path = lab.folder / "kit.json"
        value = files.read(path)
        value["names"] = ["alpha"] if change == "shorter" else ["alpha", "alpha"]
        path.write_text(json.dumps(value))
    with pytest.raises(ControlError):
        runner.check(lab.folder, "demo")
    with pytest.raises(ControlError):
        runner.start(lab.folder, "demo")
    assert not list((lab.folder / "runs").iterdir())


def test_old_protocol_readable_without_importing_old_cache(lab, monkeypatch):
    from tender.control.quality import different_conditions

    package(lab.src, "alpha", "Флубрикс")
    old = run(lab)
    path = output(lab, old).parent / "run.json"
    old["model"].pop("generation")
    old["model"]["timeout"] = 300.0
    old["libraries"].pop("jsonschema")
    log = output(lab, old) / "work/alpha/logs/llm.jsonl"
    log.write_text(json.dumps({"model":"demo", "cache_hit":False}) + "\n")
    path.write_text(json.dumps(old))
    before = snapshot(path.parent)
    assert runner.summary(lab.folder, old["id"]) == old
    new = runner.start(lab.folder, "demo", count=1)
    assert "сервер модели" in different_conditions(old, new)
    assert "параметры генерации и контекст" in different_conditions(old, new)
    for provider in ("lmstudio", "strata"):
        monkeypatch.setenv(config.LLM_PROVIDER_ENV_VAR, provider)
        with pytest.raises(ControlError):
            runner.start(lab.folder, "demo", old["id"], count=1)
    assert snapshot(path.parent) == before


def test_block_cache_after_switch_and_reject_changed_budget(lab, monkeypatch):
    package(lab.src, "alpha", "Флубрикс")
    report = run(lab)
    monkeypatch.setenv(config.LLM_PROVIDER_ENV_VAR, "lmstudio")
    with pytest.raises(ControlError):
        runner.start(lab.folder, "demo", report["id"], count=1)
    lm = runner.start(lab.folder, "demo", count=1)
    assert lm["accepted"] and lm["model"]["timeout"] == 300
    assert not lm["packages"][0]["cache_hits"]
    assert lm["cache"].keys().isdisjoint(report["cache"])
    report["model"]["generation"]["limits"]["cells"][1][0] += 1
    (output(lab, report).parent / "run.json").write_text(json.dumps(report))
    with pytest.raises(ControlError):
        runner.summary(lab.folder, report["id"])


def test_control_counts_retry_but_single_cache_entry(lab, monkeypatch):
    package(lab.src, "alpha", "Флубрикс")
    orig = worker._Pipe.handle_request
    failed = False

    def request(self, req):
        nonlocal failed
        reply = orig(self, req)
        data = reply.json()
        if not failed and "items" in data["choices"][0]["message"]["content"]:
            failed = True
            data["choices"][0]["message"]["content"] = "{}"
        return httpx.Response(200, json=data)

    monkeypatch.setattr(worker._Pipe, "handle_request", request)
    report = run(lab)
    assert report["accepted"] and report["packages"][0]["llm_calls"] == 2
    assert len(report["cache"]) == 1
    journal = output(lab, report) / "work/alpha/logs/llm.jsonl"
    first, second = map(json.loads, journal.read_text().splitlines())
    assert not first["success"] and second["success"]
    assert second["attempt"] == 2
    journal.write_text(json.dumps(second)+"\n")
    with pytest.raises(ControlError):
        runner.summary(lab.folder, report["id"])

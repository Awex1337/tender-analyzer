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
        if prompt.startswith("Повтори "):
            content = prompt.removeprefix("Повтори ")
        elif data.outage:
            raise httpx.ConnectError("нет ответа")
        else:
            content = '{"items":[{"id":1,"category":"material"}]}'
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})

    data.outage = False
    data.requests = []
    monkeypatch.setattr(runner, "launch", isolated)
    monkeypatch.setattr(worker._Pipe, "handle_request", request)
    monkeypatch.setattr(worker, "versions", lambda: {})
    monkeypatch.setattr(worker, "probe_ocr", lambda settings: None)
    monkeypatch.setattr(worker.TesseractOcr, "__init__", lambda self, settings: None)
    monkeypatch.setattr(runner, "environment", lambda: {"commit": "a" * 40, "dirty": False})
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
        "ready": False, "model": "недоступна", "ocr": "доступно",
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
    def response(request):
        assert request.url.path.endswith("/chat/completions")
        return httpx.Response(200, json={"model": "demo"})

    with httpx.Client(base_url=config.DEFAULT_LLM_BASE, transport=httpx.MockTransport(response)) as client:
        assert launch._answer(client, {"model": "demo"}, "demo")["status"] == 200
        assert not launch._answer(client, {"model": "wrong"}, "wrong")["status"]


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

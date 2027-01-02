"""Локальная диагностика без тендеров, кэшей и сохранения ответов модели."""

import argparse
import json
import subprocess
import threading
import time
from collections import Counter
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory


def memory() -> dict[str, int]:
    """Показания всей машины в МиБ. Отсутствие счётчика не заменяется нулём."""
    result = {}
    try:
        lines = Path("/proc/meminfo").read_text().splitlines()
        values = {k.rstrip(":"): int(v) for k, v, *_ in map(str.split, lines)}
        result["RAM"] = (values["MemTotal"] - values["MemAvailable"]) // 1024
        result["доступно"] = values["MemAvailable"] // 1024
        result["swap"] = (values["SwapTotal"] - values["SwapFree"]) // 1024
    except (OSError, ValueError, KeyError):
        pass
    try:
        gpu = subprocess.run(["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
                             check=True, capture_output=True, timeout=3, text=True)
        result["VRAM"] = sum(int(s) for s in gpu.stdout.splitlines())
    except (subprocess.SubprocessError, ValueError, OSError):
        pass
    return result


@contextmanager
def monitor(*, display=False):
    stop = threading.Event()
    peaks = memory()
    print("Начало, МиБ", peaks, flush=True)

    def sample():
        while not stop.wait(1):
            values = memory()
            for key, value in values.items():
                choose = min if key == "доступно" else max
                peaks[key] = choose(peaks.get(key, value), value)
            if display:
                print(time.strftime("%H:%M:%S"), values, flush=True)

    thread = threading.Thread(target=sample)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join()
        print("Максимумы и минимум доступной памяти, МиБ", peaks)


def cases():
    from tender.assemble import classify, works_llm
    from tender.extract import llm_cells, pdf_spec, questionnaire, tz_text
    from tender.llm.prompts import load_prompt

    common = load_prompt("common") + "\n\n"
    cell = llm_cells.HardCell(cell_id="Секция!R4", sheet="Секция",
                              text="Труба медная — 3,25 м; Насос ДР-21 — 5 шт")
    yield (common + load_prompt("cells"), llm_cells.format_cell(cell),
           llm_cells.CELLS_SCHEMA, llm_cells.CellsAnswer,
           {"items": [{"cell_id": cell.cell_id, "positions": [
               dict(name="Труба медная", mark=None, quantity=3.25, unit="м", category="material"),
               dict(name="Насос ДР-21", mark="ДР-21", quantity=5, unit="шт", category="equipment"),
           ]}]})
    table = pdf_spec._format_rows(["Наименование", "Ед.", "Количество", "Масса ед., кг"],
                                  [(1, ["Кабель монтажный ЛТ-401", "м", "1,5", "19"])])
    yield (common + load_prompt("pdf_spec"), table, pdf_spec.SPEC_SCHEMA, pdf_spec.SpecAnswer,
           {"rows": [dict(row_ids=["r1"], name="Кабель монтажный ЛТ-401", mark="ЛТ-401",
                          gost=None, quantity=1.5, unit="м", note=None, category="material")]})
    yield (common + load_prompt("tz_text"),
           "c1: Поставщик обязан поставить: Вентилятор ВП-31 — 2 шт. Провести испытания за 10 дней.",
           tz_text.TZ_TEXT_SCHEMA, tz_text.TzItemsAnswer,
           {"items": [{"chunk_id": "c1", "positions": [dict(name="Вентилятор ВП-31", mark="ВП-31",
                                                           quantity=2, unit="шт", customer_supplied=False)]}]})
    yield (common + load_prompt("questionnaire"),
           "Карта заказа\nНаименование изделия: Компрессор винтовой КС-82\nЗаказать 3 шт",
           questionnaire.QUESTIONNAIRE_SCHEMA, questionnaire.QuestionAnswer,
           dict(name="Компрессор винтовой КС-82", quantity=3))
    yield (load_prompt("category"), "1. Осциллограф цифровой\n2. Лента уплотнительная",
           classify._CATEGORY_SCHEMA, classify.CategoryResponse,
           {"items": [dict(id=1, category="equipment"), dict(id=2, category="material")]})
    yield (load_prompt("row_kind"),
           "1. Шлифование поверхности | ед.: м² | таблица: Ведомость работ\n"
           "2. Автокран | ед.: маш.-ч | таблица: Ведомость работ",
           works_llm._SCHEMA, works_llm.KindResponse,
           {"items": [dict(id=1, kind="work"), dict(id=2, kind="machine")]})


def check():
    from tender.config import llm_settings
    from tender.llm.client import LLMClient, LLMError
    from tender.llm.generation import task_for

    settings = llm_settings()
    if settings.model == "auto":
        raise SystemExit("Укажите в TENDER_LLM_MODEL точное имя загруженной модели.")
    with TemporaryDirectory() as tmp:
        log = Path(tmp) / "calls.jsonl"
        client = LLMClient.from_settings(settings, use_cache=False, log_path=log)
        try:
            client.ping()
            print(settings.provider, "Проверка модели и схемы пройдена.")
            correct = 0
            offset = 0
            totals = Counter()
            for system, user, schema, answer, expected in cases():
                start = time.monotonic()
                result = client.extract_json(system, user, schema, answer)
                elapsed = time.monotonic() - start
                lines = log.read_text().splitlines()
                attempts = [json.loads(line) for line in lines[offset:]]
                offset = len(lines)
                ok = result.model_dump(mode="json") == expected
                correct += ok
                tokens = {}
                for key in ("prompt_tokens", "completion_tokens", "reasoning_tokens"):
                    counts = [a[key] for a in attempts]
                    tokens[key] = sum(counts) if None not in counts else "нет данных"
                totals.update(a["finish_reason"] for a in attempts)
                print(task_for(system), "верно" if ok else "расхождение", round(elapsed, 2), "с",
                      tokens, [a["finish_reason"] for a in attempts], flush=True)
            print(f"Точно верно {correct}/6. Завершения", dict(totals))
            return 0 if correct == 6 else 2
        except LLMError as error:
            print("Проверка остановлена.", error)
            return 1
        finally:
            client.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--memory", action="store_true", help="Только наблюдение за памятью до Ctrl+C.")
    args = parser.parse_args()
    with monitor(display=args.memory):
        if args.memory:
            try:
                threading.Event().wait()
            except KeyboardInterrupt:
                pass
        else:
            raise SystemExit(check())

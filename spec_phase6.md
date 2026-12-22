# ТЗ, фаза 6: интерфейс для тендерного отдела

**Что уже есть (фазы 1–5 в main, 881 тест).** Имена проверены по коду `d46bb3a`; планировщик код не видит, поэтому всё
нужное для заданий перечислено здесь.

- `src/tender/schema.py`: `Position` (`name`, `mark`, `gost`, `characteristics`, `quantity: float | None`, `unit`,
  `unit_raw`, `category: Category | None`, `group`, `section`, `customer_supplied`, `note`, `sources: list[SourceRef]`,
  `confidence`, `qty_conflict`, `quantity_by_source: dict[str, str]`, `flags`), `SourceRef` (`file`, `sheet`, `page`,
  `row`, `table`, `snippet`, `sheet_code`, `sheet_title`, `ocr`), `PositionList` (`tender`, `origin`, `positions`; `origin`
  — `"gold"`, `"legacy"` или `"pipeline"`), `Category.EQUIPMENT` / `Category.MATERIAL`, `RejectedPosition` (`position`,
  `reason`), `NodeDetail` (`node`, `count`, `position`), `save_positions(path, positions)`, `load_positions(path)`.
  `file`, `sheet`, `page`, `row`, `table`, `ocr` — поля **источника** (`position.sources[0]`), а не позиции; `sources` может
  быть пустым. Незнакомый аргумент (`Position(source=…)`) молча теряется: правильно только `sources=[SourceRef(...)]`.
- `src/tender/config.py`: `data_dir()`, `gold_dir()`, `work_dir(slug)`; папка данных — переменная `TENDER_DATA_DIR`.
- `src/tender/ingest/pipeline.py`: `build_inventory(raw_dir, work_dir, slug, keep=False) -> Inventory`; пишет
  `work_dir/inventory.json` и копию пакета в `work_dir/files`. `ingest/inventory.py`: `DocType`, `DocumentRecord` (`path`,
  `ext`, `size`, `pages`, `has_text_layer`, `scan_pages`, `doc_type`, `doc_type_reason`, `relevant`, `duplicate_of`,
  `converted_from`, `converted_to`, `status`, `warnings`), `Inventory` (`tender`, `created_at`, `documents`, `warnings`,
  `rules_version`), `load_inventory(path)`, `save_inventory(inv, path)`. `ingest/classify.py`: `is_relevant(doc_type)`.
- `src/tender/extract/run.py`: `run_extract(slug, llm=None, only=None, ocr=None) -> ExtractSummary` (`warnings`,
  `llm_calls`…). `extract/base.py`: `WorkItem` (`name`, `unit`, `quantity`, `file`, `sheet`, `section`, `row`), `MachineItem`
  (`name`, `mark`, `quantity`, `purpose`, `file`, `table`, `row`).
- `src/tender/assemble/pipeline.py`: `run_assemble(slug, llm=None) -> AssembleSummary` (`positions`, `warnings`…).
  `assemble/store.py`: `read_json_list(path, model) -> list` (нет файла — пустой список).
- Рабочая папка `work/<slug>/`: `files/`, `inventory.json`, `positions.json`, `result.json` (`PositionList`), `rejected.json`
  (список `RejectedPosition`), `node_details.json` (`NodeDetail`), `works.json` (`WorkItem`), `machines.json`
  (`MachineItem`), `dismantled.json` (`Position`), `result.xlsx`, `logs/`. Сырой пакет — `tenders/<slug>/raw/`.
- `src/tender/export/result_xlsx.py`: `export_result_xlsx(positions, rejected, details, works, machines, dismantled, path)`.
- `src/tender/evaluate.py`: `evaluate(gold, pred, threshold=80) -> EvalReport` (аргументы — `PositionList`; поля `missed`,
  `extras`, `quantity_mismatches` с `gold`, `pred`, `score`; `recall`, `precision`, `quantity_accuracy`, `unit_accuracy`,
  `category_accuracy` — доли). `gold.py`: `load_gold(xlsx_path, tender) -> PositionList`; нет листа «Мат» → `ValueError`.
- `src/tender/bench.py`: `read_bench_rows() -> list[BenchRow]` (`date`, `tag`, `tender`, `model`, `recall`).
- `src/tender/pdf/ocr.py`: `render_page(path, number, dpi) -> (PIL.Image, масштаб)`, страницы с 1.
- `src/tender/llm/client.py`: `LLMClient` (`base_url`, `calls`, `resolved_model`, `resolve_model()`), `LLMUnavailable`.
- `src/tender/cli.py` (argparse): `_make_llm(args, wd)` (читает `args.no_llm`, `args.no_cache`), `_make_ocr(args)` (читает
  `args.no_ocr`, `args.ocr`), `_build_parser()`; ошибки `FileNotFoundError` и `ValueError` печатаются как «Ошибка: …».

**Цель:** сотрудник без консоли загружает пакет тендера, ждёт, получает перечень с подсветкой мест, которые нужно
проверить, видит, откуда взята каждая строка, правит и скачивает xlsx. Всё работает **только на этом компьютере**.

**Что показала сверка с кодом и тремя тестовыми тендерами** (проверено черновым прототипом):
1. Подсветка по `confidence < 0.7` не годится: в одном тендере красит 10 верных строк из 15, в другом отмечает 2 вместо 14.
   Правило листа «Проверка» даёт 0, 39 и 14 строк.
2. Ссылки на источники точные: все 198 ссылок на таблицы Word и все 106 на строки Excel попали в нужную строку.
   Больше половины ссылок ведут в DOCX. Три ссылки на анкеты PDF — без таблицы и строки, но со страницей.
3. `st.data_editor` раскрашивает только нередактируемые столбцы и не умеет выбирать строку. Поэтому таблица — `st.dataframe`
   (цвет и выбор строки), а правка — в форме под ней.
4. У позиций нет номера, а после пересборки порядок меняется: правки привязываются к версии `result.json`.
5. Если модель задана явно (`TENDER_LLM_MODEL`), `resolve_model()` не обращается к серверу, и выключенный сервер
   обнаруживается только по предупреждениям. Нужна явная проверка.
6. Сверка с эталоном на 140 позициях идёт до 4 секунд: на каждое нажатие её не пересчитывать.
7. На листе «Отброшено» столбец «Источник» пуст для DOCX: туда пишется только лист или страница.

## 0. Главный принцип: общие правила, не подгонка

Тестовые тендеры — только примеры. Другие тендеры оформлены иначе. Поэтому:
- каждое правило формулируется для любого документа, а не под конкретную таблицу или фразу;
- тесты — только на синтетических данных, созданных в тестах, и проверяют **несколько написаний** одного и того же;
- имена реальных файлов, номера таблиц и тексты из реальных тендеров в коде и тестах не использовать;
- извлечение и сборка не подстраиваются под ошибки эталона;
- ничего не исчезает молча: удалённое пользователем и непринятые правки тоже видны.

Существующие тесты должны проходить. Русские сообщения сохранять дословно. Новые тесты — в **новых** файлах. Правила
извлечения, сборки и сверки в этой фазе не меняются; `pdf/table.py`, `extract/pdf_spec.py` и `evaluate.py` не трогать.
Новая зависимость одна: `streamlit>=1.69,<2` (pandas приходит с ней). Логика не живёт в экранах: экраны вызывают
обычные функции, которые проверяются без Streamlit.

## 1. Общие функции

### 1.1 Что проверить (`src/tender/review.py`, новый)
Перенести из `export/result_xlsx.py` без изменения поведения и без подчёркивания в имени: `NO_UNIT`, `CUSTOMER_NOTE`,
`IGNORED_CHECK_FLAGS`, `CONFIDENCE_LIMIT`, `FLAG_TEXTS`, `QTY_CONFLICT_TEXT`, `NO_QUANTITY_TEXT`, `name_with_mark(p)`,
`unit_or_dash(p)`, `note_text(p)` (бывшая `_note`), `first_source(p)` (бывшая `_source`), `sheet_page(source)`,
`quantity_variants(p)`, `check_reasons(p) -> list[str]`, `needs_check(p) -> bool`. `result_xlsx.py` импортирует их оттуда,
своих копий не остаётся. Книга и экран берут правило из одного места.
Тесты: `confidence` 0.59 → «уверенность 0.59», 0.6 → проверять не нужно; `summed` не считается; `qty_conflict`, пустое
количество, `units_differ` дают русские причины; множество строк листа «Проверка» совпадает с `needs_check`.

### 1.2 Место источника (`review.py`, `export/result_xlsx.py`)
`source_place(source) -> str`: непустые части через «, »: имя файла (`source.file`), «лист «{sheet}»», «стр. {page}», «таблица
{table}», «строка {row}»; если есть `row`, но нет `table`, `sheet` и `page`, — «абзац {row}». `None` → «». На листах «Отброшено» и
«Состав узлов» в столбец «Источник» писать `source_place(...)`.
Тесты: Word с таблицей, Word с абзацем, Excel, PDF только со страницей, `None`.

### 1.3 Ход извлечения (`extract/run.py`)
1. В `run_extract` последний необязательный аргумент `on_progress: Callable[[int, int, str], None] | None = None`.
   Перед разбором каждого документа с `relevant=True` (с учётом `only`) — вызов `on_progress(номер с 1, всего, doc.path)`,
   в том числе для неподдерживаемого типа.
2. `is_supported(doc_type: DocType, ext: str) -> bool` — `_extractor(doc_type, ext) is not None`. Поддерживаются: `VOR` —
   `.xlsx`, `.xlsm`, `.pdf`; `TECH_PART` — `.docx`; `SPEC_DRAWING` и `QUESTIONNAIRE` — `.pdf`.
Тесты: опись из трёх документов, один `relevant=False` → вызовы `(1, 2, …)`, `(2, 2, …)`; таблица поддерживаемых типов.

### 1.4 Проверка сервера модели (`llm/client.py`)
`LLMClient.ping() -> None`: GET `{base_url}/models` с таймаутом 5 секунд; `httpx.TransportError` (сюда входит таймаут) или
код не 200 → `LLMUnavailable` с сообщением «сервер LLM недоступен: …». `resolve_model` не менять. Тест — через
`httpx.MockTransport`.

## 2. Очередь и обработчик (`src/tender/jobs/`, новый пакет)

Обработка идёт в отдельном процессе: страницу можно закрыть. Без Redis и Celery: очередь — папка `<data_dir>/queue/`.

### 2.1 `jobs/queue.py`
- `Job`: `id: str`, `slug: str`, `steps: list[Literal["ingest", "extract", "assemble"]]` (по умолчанию все три),
  `no_llm: bool = False`, `no_ocr: bool = False`.
- `JobStatus`: `id`, `slug`, `state: Literal["queued", "running", "done", "error", "stopped"] = "queued"`, `step: str | None`,
  `doc: str | None`, `doc_no: int = 0`, `doc_total: int = 0`, `llm_calls: int = 0`, `started_at`, `finished_at`
  (`datetime | None`), `error: str | None`, `warnings: list[str]`.
- Файлы: `{id}.job.json`, `{id}.status.json`, `{id}.stop`. `id` — `{%Y%m%d-%H%M%S-%f}-{slug}`: порядок имён = порядок
  постановки. Любая запись — во временный файл `{имя}.tmp` рядом и `os.replace`.
- Функции: `queue_dir()`, `submit(slug, steps=None, no_llm=False, no_ocr=False) -> Job` (у тендера уже есть задание `queued` или
  `running` → `ValueError("тендер {slug} уже обрабатывается")`), `read_job(id)`, `read_status(id)`, `write_status(status)`,
  `list_statuses() -> list[JobStatus]` (по возрастанию `id`; нет папки — пустой список), `latest_status(slug) -> JobStatus | None`,
  `request_stop(id)` (`queued` → сразу `stopped` и `finished_at`; `running` → файл `{id}.stop`; иначе ничего),
  `stop_requested(id) -> bool`, `beat()` (пишет `worker.json`: `{"pid": os.getpid(), "time": time.time()}`), `clear_beat()` (удаляет
  `worker.json`, если там свой `pid`), `worker_alive(max_age=15.0) -> bool`: отметка свежая **и** процесс `pid` существует
  (`os.kill(pid, 0)`; `ProcessLookupError` → не жив, `PermissionError` → жив). Одной свежести мало: после закрытия программы отметка
  ещё 15 секунд выглядит живой, и при быстром повторном запуске обработчик не запустился бы.

### 2.2 `jobs/runner.py`
`run_job(job_id, make_llm: Callable[[str], Any], make_ocr: Callable[[], Any]) -> JobStatus`. Состояние `running`, `started_at`, затем шаги
из `job.steps`; перед каждым — `step`, обнулить `doc`, `doc_no`, `doc_total`, `write_status`, `print` строки «Шаг: опись» /
«Шаг: извлечение» / «Шаг: сборка».
1. `ingest`: `build_inventory(data_dir() / "tenders" / slug / "raw", work_dir(slug), slug)` — всегда заново.
2. Модель создаётся один раз перед первым шагом, которому она нужна (`extract` или `assemble`), если `no_llm=False`: `make_llm(slug)`,
   затем `ping()`. `None` или `LLMUnavailable` → модель `None` и **одно** предупреждение «модель недоступна, обработка идёт без неё».
3. `extract`: `run_extract(slug, llm, ocr=…, on_progress=…)`; `ocr` — `None` при `no_ocr`, иначе `make_ocr()`. `on_progress` пишет номер,
   число документов, имя, `llm.calls` в статус и строку «Документ 2 из 5: имя» в вывод.
4. `assemble`: `run_assemble(slug, llm)`.
`warnings` описи, извлечения и сборки добавляются в статус. Успех — `done`; любое исключение — `error`, текст в `error`,
полная трассировка — `traceback.print_exc()`. В обоих случаях — `finished_at`.
Тесты: синтетический тендер (DOCX с таблицей «Наименование | Ед. изм. | Кол-во»), `no_llm`, `no_ocr` → `done`, есть
`result.json`; нет папки `raw` → `error`; `make_llm` вернул `None` → предупреждение ровно одно.

### 2.3 `jobs/worker.py`
- `job_command(job_id) -> list[str]`: `[sys.executable, "-m", "tender.cli", "job", "--id", job_id]`.
- `recover()`: все `running` → `error`, «обработка прервана».
- `run_next(command=job_command, poll=0.5) -> str | None`: первое `queued`. Сразу `running` и `started_at`, затем дочерний процесс
  `subprocess.Popen(..., start_new_session=True)`, вывод — в `work/<slug>/logs/job.log` (папку создать), в окружении
  `PYTHONUNBUFFERED=1`. Пока он жив: `beat()`, проверка `stop_requested`. Остановка — `os.killpg` с `SIGTERM`, через 5 секунд
  `SIGKILL` (вместе с tesseract и soffice), статус `stopped`. Процесс завершился, а статус остался `running` → `error`,
  «обработка прервана, код {код}». В `finally`: живой дочерний процесс останавливается так же.
- `run_worker(once=False, poll=0.5)`: `worker_alive()` → `ValueError("обработчик уже запущен")`; `recover()`; цикл `beat()`, `run_next()`,
  пауза `poll`, когда очередь пуста; `once` — выполнить очередь и выйти. По `SIGTERM`, `SIGHUP` и `SIGINT` — `SystemExit`, чтобы сработал
  `finally`; в `finally` — `clear_beat()`. Обработчик сигнала сначала ставит всем трём `signal.SIG_IGN`, потом бросает `SystemExit`: при
  закрытии окна приходят два сигнала подряд (от терминала и от `run_ui`), и второй иначе прерывает `finally`, а задание остаётся работать.
  В `finally` ничего не печатать: терминала уже нет. `SIGHUP` приходит, когда закрывают окно терминала: без него задание, запущенное с
  `start_new_session=True`, продолжает работать само по себе.
Тесты с подставной командой `[sys.executable, "-c", …]`: код 7 → «обработка прервана, код 7»; `time.sleep(60)` и `request_stop` →
`stopped` быстрее 10 секунд; `recover`; свежая отметка с `pid` завершённого процесса → `worker_alive()` ложно; обработчик в отдельном
процессе получает `SIGHUP`, через 0,5 секунды `SIGTERM`, а дочерний процесс `SIGTERM` не слушает → дочерний процесс остановлен,
`worker.json` удалён.

### 2.4 Команды (`jobs/commands.py`, новый; `cli.py`)
`add_commands(subcommands)` добавляет `worker [--once]` и `job --id <id>` (служебная). В `cli.py` — импорт и один вызов в
`_build_parser`. Обработчик `job` импортирует `_make_llm`, `_make_ocr` из `tender.cli` **внутри функции** (иначе круговой импорт) и
передаёт им `argparse.Namespace(no_llm=job.no_llm, no_cache=False, ocr=None, no_ocr=job.no_ocr)`; код возврата 0 только при
`done`. Тест: `submit(..., no_llm=True, no_ocr=True)`, затем `main(["worker", "--once"])` на синтетическом тендере → `done`.

## 3. Тендеры, правки описи, правки перечня

### 3.1 Папки тендеров (`src/tender/workspace.py`, новый)
- `slugify(title) -> str`: нижний регистр, русские буквы латиницей (ж zh, й y, х h, ц ts, ч ch, ш sh, щ sch, ы y, э e, ю yu,
  я ya, ё e, ъ и ь — пусто, остальные по одной букве), `[^a-z0-9]+` → «-», края обрезать, не длиннее 60, пусто → `tender`.
  «ПС 220 кВ Южная (АБ)» → `ps-220-kv-yuzhnaya-ab`; «Щит  №5» → `schit-5`; «!!!» → `tender`; «../../etc» → `etc`.
- `TenderInfo`: `slug`, `title`, `created_at: datetime`, `has_result: bool`, `has_gold: bool`, `status: JobStatus | None`.
- `list_tenders() -> list[TenderInfo]`: папки `<data_dir>/tenders/*`, где есть `raw`, новые сверху. Название и дата — из
  `tenders/<slug>/tender.json`, а без него — `slug` и время изменения папки (так устроены тендеры, заведённые вручную).
- `create_tender(title, files, book=None) -> str`: `files` — список `(имя, файловый объект)`, `book` — такая же пара или `None`.
  Пустое название → `ValueError("Введите название тендера")`; нет файлов → `ValueError("Добавьте файлы тендера")`. От имени файла
  берётся только последняя часть (разделители `/` и `\`); повтор имени — «имя (2).pdf». Сначала всё пишется в
  `tenders/.<slug>.tmp`, потом переименовывается; при ошибке временная папка удаляется. Занятый `slug` → `slug-2`, `slug-3`.
  Книга кладётся рядом с `raw`, читается `load_gold` и сохраняется в `gold_dir() / f"{slug}.json"`; книга без листа «Мат» →
  ошибка, тендер не создаётся.

### 3.2 Правки описи (`ingest/overrides.py`, новый; `ingest/pipeline.py`)
Файл `work/<slug>/inventory.overrides.json`: `{путь: {"doc_type": "VOR" или null, "relevant": true, false или null}}`. Модель
`DocOverride`, `load_overrides(path)`, `save_overrides(path, overrides)`, `apply_overrides(inv, overrides) -> Inventory` (копия):
- тип задан → `doc_type`, причина «исправлено вручную», `relevant` = `is_relevant(тип)` и документ не дубль, не исходник
  конвертации, `status == "ok"`;
- `relevant` задан → это значение, но для исходника конвертации (`converted_to`) и для `status` не `ok` всегда `False`;
- пути нет в описи → пропустить, добавить в `inv.warnings` «правка описи не применена, файла нет: {путь}».
`build_inventory` применяет правки перед `save_inventory` — тогда их учитывают и экран, и консоль.
Тесты: тип `UNKNOWN` → `TECH_PART`; дубль включён вручную; `.doc`, у которого есть `.docx`, не включается; опись без файла правок
не меняется.

### 3.3 Правки перечня (`src/tender/edits.py`, новый)
`result.json` не меняется; правки — отдельно, в `work/<slug>/edits.json`.
- `RowEdit`: `index: int` (номер в `result.json`), `before: Position`, `after: Position | None = None`, `checked: bool = False`,
  `deleted: bool = False`. `Edits`: `base: str`, `rows: list[RowEdit]`, `added: list[Position]`.
- `result_version(path) -> str` — SHA-256 файла. `load_edits(path) -> Edits | None`, `save_edits(path, edits)` — через временный файл.
- `set_row(edits, index, before, *, after=None, checked=None, deleted=None) -> Edits`: одна запись на строку; `None` — не
  менять; запись без изменений, отметки и удаления убирается. Входной объект не меняется.
- `final_positions(positions, edits) -> tuple[list[Position], list[RejectedPosition]]`: порядок исходный, добавленные — в конце; удалённые —
  в списке отброшенных с причиной «удалено пользователем»; у проверенных (`checked`) — `qty_conflict=False`, `flags=[]`,
  `confidence=1.0`, поэтому они не попадают на лист «Проверка». Исключение — строка без количества: она остаётся там, даже если
  отмечена, пока количество не введут. Входные объекты не менять.
Тесты: изменение, удаление, добавление, отметка (с количеством — `needs_check` ложно, без количества — истинно); два изменения одной строки — одна запись; возврат к исходному убирает запись.

### 3.4 Перенос правок после пересборки (`edits.py`)
- `position_key(p)`: `name`, `mark`, `quantity`, `unit` и `file`, `sheet`, `page`, `table`, `row` первого источника (или `None`).
  На трёх тестовых тендерах ключ различает все строки.
- `transfer_edits(edits, positions, base) -> tuple[Edits, list[RowEdit]]`: правка переносится, если `position_key(before)` совпал ровно с
  одной ещё не занятой строкой; остальные возвращаются списком. Добавленные строки переносятся всегда.
- `transfer_saved(wd) -> list[RowEdit]`: старый файл копируется в `edits.{первые 8 знаков base}.json`, новый сохраняется, непринятые
  возвращаются и пишутся в `edits_lost.json`.
Тесты: перемешанный перечень → всё перенесено; строка исчезла или количество изменилось → в непринятых; две одинаковые
строки → в непринятых.

### 3.5 Выгрузка (`src/tender/edited_export.py`, новый)
- `build_edited_xlsx(slug) -> bytes`: `result.json` и правки той же версии → `final_positions`; отброшенные = `rejected.json` + удалённые;
  остальное — из файлов рабочей папки; `export_result_xlsx` во временную папку, вернуть байты. Правки другой версии не
  применять: `ValueError("правки относятся к прежней сборке, сначала перенесите их")`.
- `write_feedback(slug) -> Path`: `work/<slug>/feedback.jsonl` пишется целиком заново, строка на правку: `tender`, `action` (`changed`,
  `deleted`, `added`, `checked`), `before`, `after`, `source` (`source_place` первого источника).
Тест: правка количества и добавленная строка → `load_gold` по книге видит их; удалённая — на листе «Отброшено».

## 4. Откуда взято (`src/tender/preview.py`, новый)

- `document_path(wd, file) -> Path | None`: путь внутри `wd / "files"`; выход за папку или отсутствие файла → `None`.
- `TablePreview`: `header: list[str]`, `rows: list[list[str]]`, `numbers: list[int]`, `highlight: int` (номер нужной строки).
- `docx_table(path, table, row, around=5) -> TablePreview | None`. Таблицы нумеруются с 1 среди **прямых** потомков `document.element.body` с
  тегом `tbl`; строки — `_aligned_rows(Table(элемент, document))` из `tender.extract.docx_tables`; `row` считается с 1 и включает
  шапку: нужная строка — `rows[row - 1]`. Шапка — первая строка таблицы. Нет таблицы или строки → `None`.
- `xlsx_rows(path, sheet, row, around=5) -> TablePreview | None`: `openpyxl` с `data_only=True, read_only=True`; номера строк — как в
  Excel; полностью пустые столбцы убрать; `header` — буквы столбцов. Книгу закрыть.
- `pdf_page(path, page, dpi=110) -> bytes`: PNG через `render_page`.
Тесты: DOCX с двумя таблицами и объединённой ячейкой; книга с двумя листами; строка у края; PDF — из `reportlab`;
`../` в имени файла → `None`.

## 5. Экраны (`src/tender/ui/`, новый пакет)

Общее:
- `ui/app.py` — единственный скрипт Streamlit: `st.set_page_config(layout="wide")`, слева выбор тендера
  (`st.sidebar.selectbox`, `key="slug"`) и экрана (`st.sidebar.radio`, `key="screen"`); таблица `SCREENS: dict[str, Callable[[str | None], None]]`.
  Экран — модуль с функцией `render(slug)`. В конце файла — вызов `main()`; никто этот файл не импортирует.
- `ui/state.py`: `go(screen, slug=None)` меняет `st.session_state`. Вызывать **только** из `on_click`: менять значение виджета после его
  создания Streamlit запрещает. Все кнопки, меняющие данные, работают через `on_click`; ошибка кладётся в
  `st.session_state["error"]`, показывается один раз через `st.error`.
- Тесты: `AppTest.from_file(Path(tender.ui.__file__).with_name("app.py"), default_timeout=30)`; данные — `monkeypatch.setenv("TENDER_DATA_DIR", …)`.
  Нажатие — `at.button(key=…).click().run()`, файлы — `at.file_uploader(key=…).set_value([(имя, байты, тип)])`, выбор строки —
  `at.session_state["positions-0"] = {"selection": {"rows": [1], "columns": [], "cells": []}}` и `at.run()`. У каждого виджета свой `key`.
  В каждом тесте — `assert not at.exception`.

1. **«Тендеры»** (`ui/tenders.py`): название, дата, состояние — «не обработан», «в очереди», «в работе», «готов», «ошибка»,
   «остановлен» (последнее задание, а без заданий — «готов», если есть `result.json`), полнота последнего замера
   из `read_bench_rows()`. Кнопка «Открыть» ведёт на «Перечень» или, если его нет, на «Ход обработки».
2. **«Новый тендер»** (`ui/upload.py`): название, файлы (`accept_multiple_files=True`, любые типы, в том числе zip, rar, 7z),
   необязательная книга «Расчет». «Обработать» → `create_tender`, `submit`, переход на «Ход обработки».
3. **«Ход обработки»** (`ui/progress.py`): `@st.fragment(run_every=3)`; шаг, документ «2 из 5», имя, прошло времени, вызовы LLM,
   предупреждения, последние 30 строк `logs/job.log`. «Остановить» → `request_stop`; «Обработать заново» → `submit`. Когда задание
   закончилось — один `st.rerun()`. `worker_alive()` ложно → «Обработчик не запущен. Закройте программу и запустите её снова».
   После остановки или ошибки: «Обработка не закончена, перечень может не соответствовать документам».
4. **«Опись»** (`ui/inventory.py`): `st.data_editor` (раскраски нет, правятся два столбца): файл, тип (`SelectboxColumn` с
   русскими подписями типов), участвует, дубль, скан, предупреждения. «Сохранить» → `save_overrides` только с отличиями и
   `apply_overrides` к сохранённой описи; «Сохранить и обработать заново» — ещё и `submit`. Участвует документ, для которого
   `is_supported` ложно, → предупреждение «этот тип с расширением {ext} программа не разбирает».
   Чистая функция `changed_overrides(inv, rows, old)` отдельно от экрана, с тестом.
5. **«Перечень»** — главный экран, четыре модуля:
   - `ui/rows.py` (без Streamlit): `Row` (`index: int | None`, `added_no: int | None`, `position`, `edited`, `checked`), `build_rows(positions, edits)`,
     `filter_rows(rows, only_check, category, group, text)` (текст — подстрока `norm_text` в имени с маркой и примечании), `row_color(row)`,
     `parse_quantity(text) -> float | None`: пробелы (и неразрывные) убрать, «,» → «.», пусто → `None`, затем только
     `\d+(?:\.\d+)?`, иначе `ValueError("Количество должно быть числом")`. «1 250,5» → 1250.5; «12 шт», «-5», «1,2,3» — ошибка.
   - `ui/positions.py`: сводка «Позиций 118, проверить 39», фильтры, таблица. Столбцы: №, наименование с маркой, ед., кол-во,
     категория, группа, примечание, что проверить (`check_reasons` через «; »), источник (`source_place`), правка («изменено»,
     «добавлено», «проверено»). Цвет: `qty_conflict` — красный `#ffe3e3`; иначе `needs_check` — жёлтый `#fff3bf`; иначе
     `customer_supplied` — серый `#e9ecef`; текст на цветном фоне всегда `#212529`, чтобы читалось в тёмной теме. Цвет не
     единственный признак: причина написана в столбце. Таблица — `st.dataframe(df.style…, on_select="rerun", selection_mode="single-row",
     hide_index=True, key=f"positions-{n}")`; счётчик `n` в `st.session_state` увеличивается при смене фильтра и после сохранения,
     иначе выбор укажет на другую строку.
   - `ui/edit_form.py`: форма выбранной строки: наименование, марка, ед., количество (текстом), категория, примечание;
     «Сохранить», «Проверено», «Удалить», «Вернуть как было»; под таблицей — «Добавить строку». Для `qty_conflict` показать
     `quantity_by_source` по документам.
   - `ui/source_view.py`: «Откуда взято» по всем источникам строки (`st.tabs`, если их несколько): `source_place`; Word и Excel — таблица с
     выделенной строкой; PDF — картинка страницы (`st.cache_data`, ключ — путь, время изменения и страница); всегда —
     «Исходный текст» (`snippet`). Нет ни таблицы, ни страницы — только текст. Файла нет → «Файл не найден, показан
     только исходный текст». `sheet_title` не показывать: там бывает фамилия из штампа.
   Кнопка «Подготовить xlsx», после неё — «Скачать xlsx» (`st.download_button`, `{slug}.xlsx`). Правки прежней версии: сообщение,
   кнопка «Перенести правки», список непринятых; до переноса форма недоступна.
6. **«Отброшено и узлы»** (`ui/extra.py`): вкладки «Отброшено» (`rejected.json` и удалённые, с причиной), «Состав узлов»,
   «Работы», «Машины», «Демонтаж». На «Отброшено» выбор строки и «Вернуть в перечень»: из `rejected.json` — копия позиции
   в `added`, удалённая пользователем — снять удаление.
7. **«Качество»** (`ui/quality.py`), только при наличии эталона: «Рассчитать» → `evaluate` до правок и после; результат хранить в
   `st.session_state` вместе с версией `result.json` и правок и не пересчитывать при каждом нажатии; пропущено, лишнее,
   не совпало количество; последние замеры `read_bench_rows()`. Кнопка «Выгрузить правки» → `write_feedback`.

## 6. Запуск (`ui/launch.py`, новый)

`tender ui [--port 8501] [--no-browser]` (добавить в `jobs/commands.py`). `streamlit_command(port, headless) -> list[str]`:
`[sys.executable, "-m", "streamlit", "run", <путь к app.py>, "--server.address", "127.0.0.1", "--server.port", …, "--server.headless", "true" или "false",
"--server.showEmailPrompt", "false", "--browser.gatherUsageStats", "false", "--server.maxUploadSize", "2048", "--server.fileWatcherType", "none",
"--client.toolbarMode", "minimal"]`. Статистика Streamlit выключается обязательно: наружу не уходит ничего. Адрес другим сделать
нельзя, ключа для этого нет. Ключи проверены запуском на Streamlit 1.69.
`run_ui`: если `worker_alive()` ложно — запустить `tender worker` дочерним процессом; затем Streamlit; при выходе и Ctrl+C остановить
свои процессы (обработчику дать 15 секунд). `SIGTERM` и `SIGHUP` — как Ctrl+C: закрытие окна терминала выключает программу целиком. Порт занят:
если `http://127.0.0.1:{port}/_stcore/health` отвечает 200 и `worker_alive()` — программа уже запущена (второе нажатие на ярлык):
напечатать «Программа уже запущена, открываю страницу», `webbrowser.open` (кроме `--no-browser`), код возврата 0; иначе
`ValueError("порт {port} занят, укажите другой: --port")`.
Тесты: состав команды (адрес, выключенная статистика); `run_ui` с подставным запуском останавливает обработчик; занятый порт — оба случая.

Ярлык, чтобы запускать без консоли: `tender ui --install-shortcut` → `install_shortcut(apps_dir=None) -> Path` пишет
`~/.local/share/applications/tender-analyzer.desktop` и печатает путь, сервер не запускает. Содержимое: `[Desktop Entry]`, `Type=Application`,
`Name=Анализ тендеров`, `Exec="{sys.executable}" -m tender.cli ui`, `Terminal=true` (окно видно, закрыть его — выключить программу).
Ярлык не видит переменных из `.bashrc`, поэтому все заданные непустые переменные `TENDER_*` (папка данных, модель, OCR) записываются по
алфавиту: `Exec=env "TENDER_DATA_DIR={значение}" "TENDER_LLM_MODEL={значение}" "{sys.executable}" -m tender.cli ui`. Знак `%` в значениях
удваивается. Напечатать «Изменили настройки TENDER_* — создайте ярлык заново». Тесты — в `tmp_path`: без переменных, с двумя, с `%`.

## 7. Не входит

- доступ с других компьютеров (`--lan`), пароль, пользователи и права: сервер слушает только `127.0.0.1`;
- две ошибки сверки (короткое имя внутри длинного, слитная скобка) и хвост «, м» в имени узла — фаза 5.1;
- новые правила извлечения, справочник состава узлов, анкеты Excel и DOCX — фаза 5.1;
- выделение строки прямо на картинке PDF, правка ячеек внутри таблицы, удаление тендера с экрана;
- изменение правил по `feedback.jsonl`: файл только накапливается; цены — фаза 7.

## 8. Порядок задач

Одна задача — один пункт, порядок не менять. После двоеточия — файлы, которые меняются. В задаче давать все нужные сигнатуры
из этого ТЗ; файл предыдущей задачи, от которой зависит новая, указывать в `read`.

1. Что проверить (1.1): `src/tender/review.py`, `src/tender/export/result_xlsx.py`, `tests/test_review.py`.
2. Место источника (1.2): `src/tender/review.py`, `src/tender/export/result_xlsx.py`, `tests/test_source_place.py`.
3. Ход извлечения (1.3): `src/tender/extract/run.py`, `tests/test_extract_progress.py`.
4. Проверка сервера модели (1.4): `src/tender/llm/client.py`, `tests/test_llm_ping.py`.
5. Очередь (2.1): `src/tender/jobs/__init__.py` (со строкой документации), `src/tender/jobs/queue.py`, `tests/test_jobs_queue.py`.
6. Выполнение задания (2.2): `src/tender/jobs/runner.py`, `tests/test_jobs_runner.py`.
7. Обработчик (2.3): `src/tender/jobs/worker.py`, `tests/test_jobs_worker.py`.
8. Команды `worker` и `job` (2.4): `src/tender/jobs/commands.py`, `src/tender/cli.py`, `tests/test_cli_jobs.py`.
9. Папки тендеров (3.1): `src/tender/workspace.py`, `tests/test_workspace.py`.
10. Правки описи (3.2): `src/tender/ingest/overrides.py`, `src/tender/ingest/pipeline.py`, `tests/test_ingest_overrides.py`.
11. Правки перечня (3.3): `src/tender/edits.py`, `tests/test_edits.py`.
12. Перенос правок (3.4): `src/tender/edits.py`, `tests/test_edits_transfer.py`.
13. Выгрузка с правками (3.5): `src/tender/edited_export.py`, `tests/test_edited_export.py`.
14. Откуда взято, функции (4): `src/tender/preview.py`, `tests/test_preview.py`.
15. Каркас (5, общее): `pyproject.toml`, `src/tender/ui/__init__.py` (со строкой документации), `src/tender/ui/state.py`, `src/tender/ui/app.py` (пустой список экранов, без ошибок), `tests/test_ui_app.py` (проверять только, что приложение открывается: экраны добавят следующие задачи).
16. Экран «Тендеры» (5, п. 1): `src/tender/ui/tenders.py`, `src/tender/ui/app.py`, `tests/test_ui_tenders.py`.
17. Экран «Новый тендер» (5, п. 2): `src/tender/ui/upload.py`, `src/tender/ui/app.py`, `tests/test_ui_upload.py`.
18. Экран «Ход обработки» (5, п. 3): `src/tender/ui/progress.py`, `src/tender/ui/app.py`, `tests/test_ui_progress.py`.
19. Экран «Опись» (5, п. 4): `src/tender/ui/inventory.py`, `src/tender/ui/app.py`, `tests/test_ui_inventory.py`.
20. Строки перечня, без Streamlit (5, п. 5): `src/tender/ui/rows.py`, `tests/test_ui_rows.py`.
21. Экран «Перечень»: таблица и фильтры (5, п. 5): `src/tender/ui/positions.py`, `src/tender/ui/app.py`, `tests/test_ui_positions.py`.
22. Форма правки (5, п. 5): `src/tender/ui/edit_form.py`, `src/tender/ui/positions.py`, `tests/test_ui_edit_form.py`.
23. Панель «Откуда взято» (5, п. 5): `src/tender/ui/source_view.py`, `src/tender/ui/positions.py`, `tests/test_ui_source_view.py`.
24. Скачивание и перенос правок на экране (5, п. 5): `src/tender/ui/positions.py`, `tests/test_ui_download.py`.
25. Экран «Отброшено и узлы» (5, п. 6): `src/tender/ui/extra.py`, `src/tender/ui/app.py`, `tests/test_ui_extra.py`.
26. Экран «Качество» (5, п. 7): `src/tender/ui/quality.py`, `src/tender/ui/app.py`, `tests/test_ui_quality.py`.
27. Команда `tender ui` (6): `src/tender/ui/launch.py`, `src/tender/jobs/commands.py`, `tests/test_ui_launch.py`.
28. Ярлык (6): `src/tender/ui/launch.py`, `src/tender/jobs/commands.py`, `tests/test_ui_shortcut.py`.
29. Инструкция для отдела и команды: `docs/user-guide.md`, `README.md`.

**Готово, когда:** тесты проходят; `tender bench --assemble-only` на трёх тендерах даёт те же цифры, что до фазы; число подсвеченных
строк на экране равно числу строк листа «Проверка» (0, 39, 14); пользователь загружает через браузер архив, получает перечень,
правит две строки, скачивает xlsx, и лист «Мат» открывается без ошибок; программа, закрытая вместе с окном терминала и сразу запущенная снова, обрабатывает тендеры; коллега запускает её ярлыком и проходит тот же путь по `docs/user-guide.md`
без помощи.

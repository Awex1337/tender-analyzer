#!/usr/bin/env python3
"""
autopilot.py — облачная модель планирует и проверяет, локальная модель пишет код.

Цикл:
  1. Облачная модель (через ofox.ai) делит ТЗ на маленькие задачи -> .autopilot/plan.json
  2. Для каждой задачи Aider с локальной моделью правит код и делает коммит
  3. Скрипт запускает тесты и берёт diff
  4. Облачная модель проверяет diff и вывод тестов: "ok" или готовый промпт на исправление
  5. Исправления повторяются до --max-fix раз, потом задача помечается "нужен человек":
     её код откатывается (попытка сохраняется в ветке <ветка>-z<номер>), а задачи, которые
     зависят от её файлов, пропускаются — следующие задачи начинают с зелёных тестов

Работает в отдельной git-ветке autopilot/<дата>, ваша основная ветка не трогается.
Зависимостей кроме Python 3.10+, git и aider нет.
"""

import argparse
import datetime as dt
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

STATE_DIR = ".autopilot"
MAX_DIFF_CHARS = 30_000
MAX_TEST_CHARS = 6_000

# Тексты для моделей. Человек видит только консоль и report.md — они всегда по-русски.
# Язык общения моделей между собой выбирается флагом --prompt-lang (en экономит токены).
PROMPTS = {
    "ru": {
        "planner": """Ты — ведущий разработчик и планировщик.
Код будет писать другая, локальная модель (~35B параметров) через агент Aider.
Она видит только файлы, которые ты перечислишь в задаче, и не видит этот разговор.

Раздели ТЗ на последовательные маленькие задачи (обычно 3–10):
- каждая выполнима за один проход и затрагивает 1–4 файла;
- каждая проверяется командой тестов или сборки;
- если тестов нет, первой задачей пусть исполнитель напишет тесты.

В поле prompt пиши подробную, самодостаточную инструкцию для исполнителя:
что сделать, в каких файлах, какие функции/классы, ограничения, крайние случаи.

Ответь ТОЛЬКО JSON без пояснений и без обёртки ```. Внутри строк JSON:
- кавычки в тексте — только «ёлочки», прямые кавычки " не используй;
- переносы строк — только как \\n;
- примеры кода — без тройных обратных кавычек, просто строками с отступом.
{"tasks":[{"id":1,"title":"кратко","prompt":"подробная инструкция",
"files":["файлы, которые исполнитель создаёт или меняет"],
"read":["уже существующие файлы, которые нужно видеть, но не менять (импортируемые модули и т.п.)"],
"acceptance":"как понять, что готово"}]}
Исполнитель видит только файлы из files и read — всё, от чего зависит задача, перечисли в read.
Контекст исполнителя мал: в read клади только то, без чего задачу не сделать. Большой модуль,
от которого нужна одна функция, в read не клади — опиши в prompt её имя, параметры и что она
возвращает. Если меняемый файл уже большой (больше ~800 строк), лучше вынести новую часть в
отдельный модуль.""",
        "reviewer": """Ты — строгий рецензент кода.
Код написан другой (локальной) моделью. Ты не видел процесса генерации:
у тебя есть только задача, diff и вывод тестов.

Проверь: выполнена ли задача, нет ли ошибок, заглушек, удалённого нужного кода,
проходят ли тесты. Мелкие стилистические замечания не считаются причиной для доработки.

Ответь ТОЛЬКО JSON:
{"verdict":"ok" или "fix",
 "summary":"1–3 предложения: что сделано и что не так",
 "fix_prompt":"если fix — готовый промпт для исполнителя: что именно исправить, в каких файлах и как; если ok — пустая строка"}""",
        "spec": "ТЗ", "tree": "Файлы репозитория", "empty": "(пусто)", "none": "(нет)",
        "test_cmd": "Команда проверки",
        "no_test": "(не задана — предложи тесты в первой задаче)",
        "acceptance": "Критерий готовности",
        "rules": "Не удаляй существующую рабочую функциональность. Не оставляй заглушек и TODO вместо кода.",
        "no_edits": ("Ты не внёс ни одной правки — файлы ({names}) не изменены. Все нужные для задачи "
                     "файлы уже есть в чате (часть — только для чтения). Ничего не спрашивай и не проси "
                     "добавить файлы: сразу выдай полные блоки правок для файлов задачи."),
        "rework": "Доработка задачи «{title}».",
        "previous": "Прошлая попытка этой задачи не прошла проверку. Замечание рецензента:",
        "default_fix": "Исправь ошибки, из-за которых не проходят тесты.",
        "test_output": "Вывод тестов (код {code}):",
        "task": "Задача", "missing": "ВНИМАНИЕ: файлы задачи не созданы, пусты или не закоммичены",
        "diff": "Diff (lock-файлы не показаны)", "tests": "Тесты (`{cmd}`), код выхода {code}",
        "repair": ("Ты исправляешь синтаксис JSON. Верни тот же JSON с исправленными ошибками "
                   "синтаксиса (неэкранированные кавычки, переносы строк, запятые). Не меняй, не "
                   "сокращай и не переводи содержимое. Ответ — только JSON, без пояснений."),
    },
    "en": {
        "planner": """You are a lead developer and planner.
The code will be written by another, local model (~35B parameters) through the Aider agent.
It sees only the files you list in the task and does not see this conversation.
The specification is in Russian. Write the instructions for the executor in English.

Split the specification into small sequential tasks (usually 3–10):
- each one is doable in a single pass and touches 1–4 files;
- each one is verified by the test or build command;
- if there are no tests, the first task is to write tests.

In the prompt field write a detailed, self-contained instruction for the executor:
what to do, in which files, which functions/classes, constraints, edge cases.

LANGUAGE RULES (very important):
- title — in Russian, short: the user reads it in the console.
- prompt and acceptance — in English.
- Copy character for character, never translate or transliterate: Russian string literals,
  file names, sheet names (for example 'Мат'), keywords and phrases the code searches for
  (for example 'ведомость объемов работ', 'ол', 'тчзд'), regular expressions, and every
  message the program shows to the user (warnings, errors, CLI output, table headers).
- Messages the program shows to the user stay in Russian.
- Docstrings and code comments — in Russian, like the existing code.

Reply with JSON ONLY, no explanations and no ``` wrapper. Inside JSON strings:
- never use straight double quotes; put literals in single quotes 'like this' or in «guillemets»;
- line breaks only as \\n;
- code examples without triple backticks, just as indented lines.
{"tasks":[{"id":1,"title":"кратко по-русски","prompt":"detailed instruction in English",
"files":["files the executor creates or changes"],
"read":["existing files the executor must see but not change (imported modules etc.)"],
"acceptance":"how to tell it is done, in English"}]}
The executor sees only the files from files and read — list in read everything the task depends on.
The executor's context is small: put in read only what the task cannot be done without. Do not put
a big module in read when only one function of it is needed — describe its name, parameters and
return value in the prompt instead. If a file to change is already big (over ~800 lines), prefer
putting the new part into a separate module.""",
        "reviewer": """You are a strict code reviewer.
The code was written by another (local) model. You did not see how it was generated:
you only have the task, the diff and the test output.

Check: is the task done, are there bugs, stubs, deleted needed code, do the tests pass.
Also check that Russian literals from the task (strings, file and sheet names, keywords,
user-facing messages) are kept exactly and were not translated. Minor style remarks are
not a reason for rework.

Reply with JSON ONLY:
{"verdict":"ok" or "fix",
 "summary":"1–3 sentences IN RUSSIAN (the user reads it): what is done and what is wrong",
 "fix_prompt":"if fix — a ready prompt for the executor IN ENGLISH: what exactly to fix, in which files and how; Russian literals copied exactly; if ok — empty string"}""",
        "spec": "Specification (in Russian)", "tree": "Repository files", "empty": "(empty)", "none": "(none)",
        "test_cmd": "Test command",
        "no_test": "(not set — propose tests in the first task)",
        "acceptance": "Acceptance criteria",
        "rules": ("Do not remove existing working functionality. Do not leave stubs or TODO instead of code. "
                  "Keep Russian string literals, file names and user-facing messages exactly as given."),
        "no_edits": ("You made no edits — the files ({names}) are unchanged. All files needed for the task "
                     "are already in the chat (some are read-only). Do not ask questions and do not ask to "
                     "add files: output complete edit blocks for the task files right away."),
        "rework": "Rework of the task «{title}».",
        "previous": "A previous attempt at this task failed review. Reviewer's remark:",
        "default_fix": "Fix the errors that make the tests fail.",
        "test_output": "Test output (exit code {code}):",
        "task": "Task", "missing": "WARNING: task files were not created, are empty or not committed",
        "diff": "Diff (lock files are not shown)", "tests": "Tests (`{cmd}`), exit code {code}",
        "repair": ("You fix JSON syntax. Return the same JSON with syntax errors fixed "
                   "(unescaped quotes, line breaks, commas). Do not change, shorten or translate "
                   "the content. Reply with JSON only, no explanations."),
    },
}


# ---------------------------------------------------------------- утилиты

_CONSOLE = {"file": None, "buffer": []}


def log(msg: str) -> None:
    line = f"[{dt.datetime.now():%H:%M:%S}] {msg}"
    print(line, flush=True)
    if _CONSOLE["file"] is not None:
        _CONSOLE["file"].write(line + "\n")
        _CONSOLE["file"].flush()
    else:
        _CONSOLE["buffer"].append(line)


def start_console_log(path: Path) -> None:
    """С этого момента вывод консоли дублируется в файл (дописывается при --resume)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    f = path.open("a", encoding="utf-8")
    f.write(f"\n===== запуск {dt.datetime.now():%Y-%m-%d %H:%M:%S}: {' '.join(sys.argv)}\n")
    for line in _CONSOLE["buffer"]:
        f.write(line + "\n")
    f.flush()
    _CONSOLE["file"], _CONSOLE["buffer"] = f, []


def unique_path(path: Path) -> Path:
    """Тот же путь, а если файл уже есть (повторный запуск) — с суффиксом -2, -3…"""
    if not path.exists():
        return path
    stem, suffix = path.name.split(".", 1) if "." in path.name else (path.name, "")
    n = 2
    while True:
        cand = path.with_name(f"{stem}-{n}" + (f".{suffix}" if suffix else ""))
        if not cand.exists():
            return cand
        n += 1


def run(cmd, cwd, timeout=None, check=False):
    """Запуск команды; cmd — список или строка (строка идёт через shell)."""
    shell = isinstance(cmd, str)
    p = subprocess.run(cmd, cwd=cwd, shell=shell, text=True,
                       capture_output=True, timeout=timeout)
    if check and p.returncode != 0:
        raise RuntimeError(f"Команда упала: {cmd}\n{p.stdout}\n{p.stderr}")
    return p


def git(repo, *args, check=True):
    return run(["git", *args], cwd=repo, check=check).stdout.strip()


def tail(text: str, limit: int) -> str:
    return text if len(text) <= limit else "...(обрезано)...\n" + text[-limit:]


LOCK_FILES = ("uv.lock", "poetry.lock", "package-lock.json")


def review_diff(repo, start) -> str:
    """Diff для рецензента: сводка по файлам + изменения без lock-файлов.

    В фазе 1 рецензент первой задачи увидел только хвост uv.lock (70 тыс. символов), а не код.
    Длинный diff режется по каждому файлу отдельно, чтобы в ревью попал каждый файл.
    """
    excl = [f":(exclude){f}" for f in LOCK_FILES]
    stat = git(repo, "diff", "--stat", start, "HEAD", "--", ".", *excl, check=False)
    body = git(repo, "diff", start, "HEAD", "--", ".", *excl, check=False)
    if not body.strip():
        return ""
    if len(body) > MAX_DIFF_CHARS:
        parts = re.split(r"(?=^diff --git )", body, flags=re.M)
        parts = [x for x in parts if x.strip()]
        cap = max(2000, MAX_DIFF_CHARS // max(1, len(parts)))
        body = "\n".join(x if len(x) <= cap else x[:cap] + "\n...(файл обрезан)...\n" for x in parts)
    return f"{stat}\n\n{body}"


def extract_json(text: str):
    """Достаёт JSON из ответа модели (с ```json-обёрткой или без).

    Пробует несколько вариантов вырезки; strict=False разрешает настоящие переносы строк
    внутри строк JSON (модели так часто пишут).
    """
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end == -1:
        raise ValueError("В ответе нет JSON:\n" + text[:500])
    candidates = [text.strip(), text[start:end + 1]]
    m = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, re.S)   # жадно: код внутри не обрывает
    if m:
        candidates.insert(0, m.group(1))
    err = None
    for c in candidates:
        try:
            return json.loads(c, strict=False)
        except json.JSONDecodeError as e:
            err = e
    raise ValueError(f"битый JSON: {err}")


def spec_task_count(spec: str) -> int:
    """Число пунктов в разделе «Порядок задач» ТЗ (0 — раздела нет)."""
    m = re.search(r"^#+[^\n]*Порядок задач[^\n]*\n(.*?)(?=^#|^\*\*|\Z)", spec, re.S | re.M)
    if not m:
        return 0
    nums = [int(x) for x in re.findall(r"(?:^|\s)(\d{1,2})\.\s", m.group(1))]   # пункты бывают и в одну строку
    return max(nums) if 1 in nums else 0


def letters_count(text: str) -> int:
    """Сколько букв в тексте. Починка синтаксиса JSON меняет кавычки, запятые и экранирование,
    но не буквы: если букв стало заметно больше или меньше — модель что-то дописала или выкинула."""
    return sum(1 for c in text if c.isalpha())


class TruncatedAnswer(RuntimeError):
    """Облако упёрлось в лимит ответа. Такой ответ нельзя «чинить» — только запросить заново."""


class ReasoningOverflow(RuntimeError):
    """Весь лимит ответа ушёл на рассуждение (провайдер не соблюдает его бюджет), текста нет."""


# ---------------------------------------------------------- облачная модель

class Cloud:
    def __init__(self, base, key, model, log_dir: Path, tag="cloud", reasoning=4000, effort="low"):
        self.base, self.key, self.model = base.rstrip("/"), key, model
        self.tag = tag
        self.last_log = None
        self.repair = None           # функция починки битого JSON (локальной моделью)
        self.reasoning = reasoning   # запас лимита ответа под рассуждение, токенов
        self.effort = effort         # усилие рассуждения: low/medium/high; "" — не передавать
        self.log_dir = log_dir
        self.calls = 0
        self.tokens_in = 0
        self.tokens_out = 0

    def ask_json(self, system: str, user: str, max_tokens=4000):
        """Запрос к облачной модели, ответ — JSON. Повторяет при сбоях сети и битом JSON.

        Если ответ пришёл, но JSON в нём битый, сначала просим бесплатно починить синтаксис
        локальную модель (self.repair) — это дешевле, чем заново оплачивать весь ответ облака.
        """
        last_err = None
        bumped = False
        for attempt in range(1, 4):
            try:
                try:
                    try:
                        text = self._chat(system, user, max_tokens)
                    except ReasoningOverflow as e:
                        # Новые модели Claude рассуждают всегда, бюджет в токенах не соблюдают;
                        # управлять можно только усилием (effort) и общим лимитом ответа.
                        if max_tokens >= 64000:
                            raise
                        log(f"  облако: {e}")
                        if self.effort not in ("", "low"):
                            self.effort = "low"
                        max_tokens = min(max_tokens * 2, 64000)
                        log(f"  повторяю: усилие рассуждения {self.effort or 'по умолчанию'}, лимит "
                            f"ответа {max_tokens} токенов (оплачивается заново)")
                        text = self._chat(system, user, max_tokens)
                except TruncatedAnswer as e:
                    if bumped or max_tokens >= 64000:
                        raise
                    max_tokens, bumped = min(max_tokens * 2, 64000), True
                    log(f"  облако: {e}")
                    log(f"  повторяю запрос с лимитом ответа {max_tokens} токенов (оплачивается заново)")
                    text = self._chat(system, user, max_tokens)
                try:
                    return extract_json(text)
                except ValueError as e:
                    if not self.repair or "нет JSON" in str(e):
                        raise
                    log(f"  облако: {e}; чиню синтаксис локальной моделью (бесплатно)...")
                    fixed = self.repair(text)
                    if fixed is not None:
                        log("  JSON починен локально")
                        return fixed
                    raise
            except (urllib.error.URLError, TimeoutError, ValueError,
                    json.JSONDecodeError) as e:
                last_err = e
                log(f"  облако: попытка {attempt} не удалась ({e}); повтор")
                time.sleep(3 * attempt)
        raise RuntimeError(f"Облачная модель не ответила корректно: {last_err}")

    def _chat(self, system, user, max_tokens):
        body = {
            "model": self.model,
            "messages": [{"role": "system", "content": system},
                         {"role": "user", "content": user}],
        }
        # Модели Claude 5.x рассуждают всегда, а бюджет рассуждения в токенах провайдер не
        # соблюдает (план и ревью съедали весь лимит на рассуждение). Передаём усилие (effort)
        # и даём запас лимита под рассуждение сверх ответа. temperature с рассуждением не передаётся.
        body["max_tokens"] = max_tokens + max(self.reasoning, 0)
        if self.effort:
            body["reasoning"] = {"effort": self.effort}
        req = urllib.request.Request(
            self.base + "/chat/completions", data=json.dumps(body).encode(),
            headers={"Content-Type": "application/json",
                     "Authorization": f"Bearer {self.key}"})
        try:
            with urllib.request.urlopen(req, timeout=600) as r:
                data = json.loads(r.read())
        except urllib.error.HTTPError as e:
            detail = e.read().decode(errors="ignore")[:500]
            if e.code == 400 and self.effort and ("reason" in detail.lower() or "effort" in detail.lower()):
                log("  облако не принимает параметр reasoning — отключаю его и повторяю")
                self.effort = ""
                return self._chat(system, user, max_tokens)
            if e.code in (408, 429, 500, 502, 503, 504, 529):
                raise TimeoutError(f"HTTP {e.code} от облака (временная ошибка): {detail[:200]}") from None
            raise RuntimeError(f"HTTP {e.code} от облака: {detail}") from None
        self.calls += 1
        usage = data.get("usage") or {}
        self.tokens_in += usage.get("prompt_tokens", 0)
        self.tokens_out += usage.get("completion_tokens", 0)
        choice = (data.get("choices") or [{}])[0]
        text = (choice.get("message") or {}).get("content") or ""
        if not text.strip():
            raw = unique_path(self.log_dir / f"{self.tag}-{self.calls:03d}-empty.json")
            raw.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
            why = choice.get("finish_reason")
            spent = ((usage.get("completion_tokens_details") or {}).get("reasoning_tokens") or 0)
            if why in ("length", "max_tokens") and spent >= 0.9 * (usage.get("completion_tokens") or 1):
                raise ReasoningOverflow(
                    f"пустой ответ: все {spent} токенов ушли на рассуждение (усилие "
                    f"{self.effort or 'по умолчанию'}); сырой ответ: {raw.name}")
            hint = (" — ответ не поместился в лимит; увеличьте --cloud-max-tokens"
                    if why == "length" else "")
            err = RuntimeError if why == "length" else ValueError   # обрезанный ответ не повторяем
            raise err(f"пустой ответ (finish_reason={why}, выход {usage.get('completion_tokens')} "
                             f"токенов{hint}); сырой ответ: {raw.name}")
        why = choice.get("finish_reason")
        truncated = why in ("length", "max_tokens")
        if not truncated and not text.rstrip().endswith(("}", "```")):
            # провайдер мог не сообщить причину: ответ без закрывающей скобки и не разбирается — обрыв
            try:
                extract_json(text)
            except ValueError:
                truncated = True
        self.last_log = unique_path(self.log_dir / f"{self.tag}-{self.calls:03d}.md")
        title = "# ANSWER (ОБРЕЗАН: упёрся в лимит ответа)" if truncated else "# ANSWER"
        self.last_log.write_text(
            f"# SYSTEM\n{system}\n\n# USER\n{user}\n\n{title}\n{text}\n",
            encoding="utf-8")
        if truncated:
            raise TruncatedAnswer(
                f"ответ обрезан (finish_reason={why}, выход {usage.get('completion_tokens')} токенов, "
                f"лимит {max_tokens}); текст: {self.last_log.name}. Увеличьте --plan-max-tokens "
                f"(план) или --cloud-max-tokens (ревью)")
        return text


# ------------------------------------------------------------ сам автопилот

class Autopilot:
    def __init__(self, a):
        self.a = a
        self.t = PROMPTS[a.prompt_lang]
        self.repo = Path(a.repo).expanduser().resolve()
        self.state = self.repo / STATE_DIR
        self.logs = self.state / "logs"
        self.plan_path = self.state / "plan.json"
        self.cloud = None
        self.planner = None
        self.branch = None

    # --- подготовка
    def prepare(self):
        if not (self.repo / ".git").exists():
            sys.exit(f"{self.repo} — не git-репозиторий. Сделайте: git init && git add -A && git commit -m init")
        if shutil.which(self.a.aider_cmd.split()[0]) is None:
            sys.exit(f"Не найден aider ('{self.a.aider_cmd}'). Установка: pipx install aider-chat")
        key = os.environ.get("OFOX_API_KEY") or os.environ.get("CLOUD_API_KEY")
        if not key:
            sys.exit("Нет ключа облака. Выполните: export OFOX_API_KEY=ваш_ключ")

        self.logs.mkdir(parents=True, exist_ok=True)
        exclude = self.repo / ".git" / "info" / "exclude"
        exclude.parent.mkdir(parents=True, exist_ok=True)
        current = exclude.read_text(errors="ignore") if exclude.exists() else ""
        if f"{STATE_DIR}/" not in current:
            with exclude.open("a") as f:
                f.write(f"\n{STATE_DIR}/\n.aider*\n")

        plan_model = self.a.plan_model or self.a.cloud_model
        same = plan_model == self.a.cloud_model
        self.cloud = Cloud(self.a.cloud_base, key, self.a.cloud_model, self.logs,
                           "cloud" if same else "review", self.a.cloud_reasoning,
                           self.a.cloud_effort)
        self.planner = (Cloud(self.a.cloud_base, key, plan_model, self.logs, "plan", self.a.cloud_reasoning,
                              self.a.cloud_effort)
                        if plan_model != self.a.cloud_model else self.cloud)
        self.check_cloud_models(key, {self.a.cloud_model, plan_model})
        self.detect_local_model()
        self.cloud.repair = self.planner.repair = self.repair_json_locally

        if git(self.repo, "status", "--porcelain", "--untracked-files=no"):
            sys.exit("В репозитории есть незакоммиченные изменения. Закоммитьте или уберите их перед запуском.")

        current = git(self.repo, "rev-parse", "--abbrev-ref", "HEAD")
        saved = None
        if self.a.resume and self.plan_path.exists():
            old_plan = json.loads(self.plan_path.read_text(encoding="utf-8"))
            saved = old_plan.get("branch")
            spec_name = Path(self.a.spec).name
            # план чужого прогона: другое ТЗ, или мы уже стоим в другой ветке автопилота
            stale = (old_plan.get("spec") not in (None, spec_name)
                     or (current.startswith("autopilot/") and saved and current != saved)
                     or (old_plan.get("spec") is None and saved and not current.startswith("autopilot/")))
            if stale:
                keep = unique_path(self.state / f"plan-{(saved or 'old').replace('/', '_')}.json")
                self.plan_path.rename(keep)
                log(f"plan.json от другого прогона (ветка {saved}, ТЗ {old_plan.get('spec') or '?'}) "
                    f"не продолжаю, сохранён как {keep.name}")
                saved = None
                if not current.startswith("autopilot/"):
                    sys.exit("Нет прогона для продолжения по этому ТЗ. Запустите без --resume "
                             "или перейдите в ветку прогона (git checkout autopilot/<дата>).")
        if self.a.resume and saved:
            if current != saved:
                git(self.repo, "checkout", saved)   # чтобы не писать в main по ошибке
            self.branch = saved
            log(f"Продолжаю в ветке {saved}")
        elif self.a.resume and current.startswith("autopilot/"):
            self.branch = current
            log(f"Продолжаю в ветке {current}")
        else:
            if self.a.resume:
                log("Продолжать нечего (нет плана с веткой) — начинаю новый прогон")
                self.a.resume = False
            base = f"autopilot/{dt.datetime.now():%Y%m%d-%H%M}"
            existing = set(git(self.repo, "branch", "--format=%(refname:short)").splitlines())
            self.branch, n = base, 2
            while self.branch in existing:          # второй запуск в ту же минуту
                self.branch, n = f"{base}-{n}", n + 1
            git(self.repo, "checkout", "-b", self.branch)
            log(f"Работаю в новой ветке {self.branch}")
        self.use_run_logs()

    def use_run_logs(self):
        """Логи каждого прогона — в своей папке: .autopilot/logs/<ветка>/ (при --resume — та же)."""
        self.logs = self.state / "logs" / self.branch.replace("/", "_")
        self.logs.mkdir(parents=True, exist_ok=True)
        for c in (self.cloud, self.planner):
            if c:
                c.log_dir = self.logs
        start_console_log(self.logs / "console.log")
        log(f"Логи этого прогона: {self.logs}")

    def check_cloud_models(self, key, wanted):
        """Проверяет, что облачный сервис отвечает и знает нужные модели (ловит опечатки в имени)."""
        req = urllib.request.Request(self.a.cloud_base.rstrip("/") + "/models",
                                     headers={"Authorization": f"Bearer {key}"})
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                ids = {m.get("id", "") for m in json.loads(r.read()).get("data", [])}
        except Exception as e:
            log(f"Не удалось получить список моделей облака ({e}); проверку имён пропускаю")
            return
        missing = sorted(m for m in wanted if ids and m not in ids)
        if missing:
            similar = sorted(i for i in ids if any(w.split("/")[-1].split("-")[0] in i
                                                     for w in missing if "-" in w))[:15]
            sys.exit("Облачный сервис не знает модель: " + ", ".join(missing) +
                     ("\nПохожие: " + ", ".join(similar) if similar else "") +
                     "\nУкажите верное имя через --cloud-model / --plan-model.")
        log("Облако: ревью — " + self.a.cloud_model +
            ("" if not self.a.plan_model or self.a.plan_model == self.a.cloud_model
             else f", план — {self.a.plan_model}"))

    def repair_json_locally(self, text):
        """Просит локальную модель исправить только синтаксис JSON. None — если не вышло."""
        body = {
            "model": self.a.local_model,
            "messages": [
                {"role": "system", "content": self.t["repair"]},
                {"role": "user", "content": text}],
            "temperature": 0,
            "max_tokens": 32000,
        }
        req = urllib.request.Request(self.a.local_base.rstrip("/") + "/chat/completions",
                                     data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json",
                                              "Authorization": "Bearer local"})
        try:
            with urllib.request.urlopen(req, timeout=1800) as r:
                out = json.loads(r.read())["choices"][0]["message"]["content"] or ""
            out = re.sub(r"<think>.*?</think>", "", out, flags=re.S)
            fixed = extract_json(out)
        except Exception as e:
            log(f"  локальная починка не удалась ({e})")
            return None
        # защита: починка синтаксиса не должна менять текст — ни выкидывать, ни дописывать
        before = letters_count(text)
        after = letters_count(json.dumps(fixed, ensure_ascii=False))
        n = len(list(self.logs.glob("repaired-*.md"))) + 1
        (self.logs / f"repaired-{n:03d}.md").write_text(out, encoding="utf-8")
        if abs(after - before) > 0.03 * before + 100:
            what = "дописала" if after > before else "выкинула"
            log(f"  локальная модель {what} текст (букв было {before}, стало {after}) — не принимаю; "
                f"её вариант: repaired-{n:03d}.md")
            return None
        return fixed

    def detect_local_model(self):
        """Проверяет, что локальный сервер отвечает, и при --local-model auto берёт загруженную модель."""
        url = self.a.local_base.rstrip("/") + "/models"
        try:
            with urllib.request.urlopen(url, timeout=10) as r:
                ids = [m["id"] for m in json.loads(r.read()).get("data", [])]
        except Exception as e:
            sys.exit(f"Локальный сервер {self.a.local_base} не отвечает ({e}). "
                     "Запустите сервер в LM Studio (вкладка Developer) или llama-server.")
        if self.a.local_model == "auto":
            if not ids:
                sys.exit("На локальном сервере нет загруженной модели. Загрузите её в LM Studio.")
            chat_ids = [i for i in ids if "embed" not in i.lower()] or ids
            self.a.local_model = chat_ids[0]
        log(f"Локальная модель: {self.a.local_model} ({self.a.local_base})")

    # --- план
    def make_plan(self):
        if self.a.resume and self.plan_path.exists():
            plan = json.loads(self.plan_path.read_text(encoding="utf-8"))
            log(f"Загружен план: {len(plan['tasks'])} задач")
            return plan

        spec = Path(self.a.spec).expanduser().read_text(encoding="utf-8")
        files = git(self.repo, "ls-files").splitlines()
        tree = "\n".join(files[:400]) + ("\n...(ещё файлы)" if len(files) > 400 else "")
        readme = ""
        for name in ("README.md", "readme.md", "README.txt"):
            if (self.repo / name).exists():
                readme = (self.repo / name).read_text(errors="ignore")[:4000]
                break

        t = self.t
        user = (f"# {t['spec']}\n{spec}\n\n# {t['tree']}\n{tree or t['empty']}\n\n"
                f"# README\n{readme or t['none']}\n\n"
                f"# {t['test_cmd']}\n{self.a.test or t['no_test']}")
        log(f"Облако ({self.planner.model}) составляет план...")
        plan = self.planner.ask_json(self.t["planner"], user, max_tokens=self.a.plan_max_tokens)
        if not isinstance(plan, dict) or not isinstance(plan.get("tasks"), list) or not plan["tasks"]:
            raise RuntimeError("в ответе планировщика нет списка задач (tasks); ответ: "
                               f"{self.planner.last_log}. Запустите заново (без --resume)")
        for t in plan["tasks"]:
            t.setdefault("status", "todo")
            t.setdefault("attempts", 0)
            t.setdefault("files", [])
        self.save(plan)
        log(f"План: {len(plan['tasks'])} задач -> {self.plan_path}")
        expected = spec_task_count(spec)
        if expected and len(plan["tasks"]) < expected:
            log(f"  ВНИМАНИЕ: в ТЗ в разделе «Порядок задач» {expected} пунктов, а в плане "
                f"{len(plan['tasks'])} задач. Проверьте, что ничего не потеряно, прежде чем жать Enter")
        log(f"Полный ответ планировщика: {self.planner.last_log}")
        for t in plan["tasks"]:
            log(f"  {t['id']}. {t['title']}")

        if self.a.approve_plan:
            input("\nПроверьте/поправьте .autopilot/plan.json и нажмите Enter, чтобы начать (Ctrl+C — отмена)... ")
            plan = json.loads(self.plan_path.read_text(encoding="utf-8"))
        return plan

    def save(self, plan):
        plan["branch"] = self.branch
        plan["spec"] = Path(self.a.spec).name
        self.plan_path.write_text(json.dumps(plan, ensure_ascii=False, indent=2), encoding="utf-8")

    # --- исполнитель

    IMPORT_RE = re.compile(r"^\s*(?:from\s+(\.*[\w.]*)\s+import|import\s+([\w.]+))", re.M)

    def imported_files(self, files, tracked):
        """Файлы проекта, которые импортируют меняемые файлы (from x.y import / import x.y)."""
        found = []
        for f in files:
            path = self.repo / f
            if not f.endswith(".py") or not path.exists():
                continue
            package = Path(f).parent
            for m in self.IMPORT_RE.finditer(path.read_text(encoding="utf-8", errors="ignore")):
                name = m.group(1) or m.group(2) or ""
                if name.startswith("."):
                    dots = len(name) - len(name.lstrip("."))
                    base = package
                    for _ in range(dots - 1):
                        base = base.parent
                    rel = base.joinpath(*[p for p in name.lstrip(".").split(".") if p])
                    candidates = [rel.with_suffix(".py"), rel / "__init__.py"]
                else:
                    parts = name.split(".")
                    candidates = []
                    for root in (Path("src"), Path(".")):
                        rel = root.joinpath(*parts)
                        candidates += [rel.with_suffix(".py"), rel / "__init__.py"]
                for c in candidates:
                    c = c.as_posix()
                    if c in tracked and c not in found:
                        found.append(c)
                        break
        return found

    def context_files(self, task, files):
        """Файлы «только для чтения»: read из плана, затем модули, импортируемые меняемыми файлами.

        Весь src/ больше не добавляется: в фазе 4 он не помещался в контекст модели вместе с
        меняемыми файлами и выводом тестов. Бюджет — --context-chars минус размер меняемых
        файлов; после переполнения контекста задача повторяется с меньшим бюджетом
        (task["context_scale"]).
        """
        tracked = git(self.repo, "ls-files", check=False).splitlines()
        tracked_set = set(tracked)
        scale = float(task.get("context_scale", 1.0))
        own = sum((self.repo / f).stat().st_size for f in files if (self.repo / f).is_file())
        budget = int(self.context_budget() * scale) - own
        wanted = [f for f in task.get("read", []) if f in tracked_set]
        wanted += self.imported_files(files, tracked_set)
        if "pyproject.toml" in tracked_set:
            wanted.append("pyproject.toml")
        out, total = [], 0
        for f in dict.fromkeys(wanted):           # без повторов, порядок сохраняется
            if f in files:
                continue
            size = (self.repo / f).stat().st_size if (self.repo / f).exists() else 0
            if total + size > budget:
                log(f"  не влезает в контекст, не показываю: {f} ({size} байт)")
                continue
            out.append(f)
            total += size
        return out

    # Байт исходника на токен локальной модели. Замер на задаче 3 фазы 4.1: 79 КБ кода с русскими
    # строками ≈ 20 тыс. токенов (3,9 байта на токен); берём 3,0 — с запасом.
    BYTES_PER_TOKEN = 3.0

    def context_budget(self):
        """Байт под файлы задачи и справочные файлы.

        Явный --context-chars — как задано. Иначе от контекста модели: минус ответ модели,
        карта репозитория Aider (4096 токенов) и 6000 токенов на текст задачи, вывод тестов
        и повторный круг исправления.
        """
        if self.a.context_chars:
            return self.a.context_chars
        reserve = min(8000, self.a.local_context // 4)
        tokens = self.a.local_context - reserve - 4096 - 6000
        return max(int(tokens * self.BYTES_PER_TOKEN), 20_000)

    def model_metadata(self):
        """Сообщает Aider размер контекста локальной модели.

        Без этого Aider не знает лимит и молча отправляет слишком длинный запрос, а LM Studio
        обрезает его середину (настройка Context Overflow) — модель теряет часть кода.
        С метаданными Aider пишет в лог предупреждение, а автопилот показывает его в терминале.
        """
        path = self.state / "model-metadata.json"
        reserve = min(8000, self.a.local_context // 4)   # место под ответ модели
        path.write_text(json.dumps({f"openai/{self.a.local_model}": {
            "max_input_tokens": self.a.local_context - reserve,
            "max_output_tokens": reserve,
            "max_tokens": reserve,
            "input_cost_per_token": 0, "output_cost_per_token": 0,
            "litellm_provider": "openai", "mode": "chat"}}, indent=1), encoding="utf-8")
        return path

    def model_settings(self):
        """Лимит длины ответа локальной модели передаётся в каждом запросе Aider.

        Не зависит от настройки Limit Response Length в LM Studio (там ползунок до 2048).
        Защищает от зацикливания: модель не может генерировать бесконечно.
        """
        path = self.state / "model-settings.yml"
        path.write_text(
            f"- name: openai/{self.a.local_model}\n"
            f"  extra_params:\n"
            f"    max_tokens: {self.a.local_max_tokens}\n", encoding="utf-8")
        return path

    def run_aider(self, task, message: str, tag: str):
        """Запустить Aider; если запрос не влез в контекст и правок нет — повторить с меньшим."""
        for _ in range(3):
            before = git(self.repo, "rev-parse", "HEAD")
            overflow = self._run_aider_once(task, message, tag)
            changed = git(self.repo, "rev-parse", "HEAD") != before
            scale = float(task.get("context_scale", 1.0))
            if not overflow or changed or scale <= 0.25:
                return
            task["context_scale"] = scale / 2
            log(f"  повторяю с меньшим контекстом (доля {task['context_scale']:.2f} от бюджета)")

    # Aider добавляет в чат каждый файл, имя которого модель упомянула в ответе, и при этом
    # ВЫБРАСЫВАЕТ правки этого ответа (base_coder.send_message: check_for_file_mentions до
    # apply_updates). Поэтому в ответе с правками упоминания не обрабатываются; ответ без правок
    # («добавьте файлы X, Y») обрабатывается как обычно — файлы добавляются, модель продолжает.
    NO_MENTIONS = ("import sys; from aider.coders import base_coder as b; "
                   "_check = b.Coder.check_for_file_mentions; "
                   "b.Coder.check_for_file_mentions = lambda self, content: None "
                   "if ('>>>>>>> REPLACE' in content or '<<<<<<< SEARCH' in content) "
                   "else _check(self, content); "
                   "from aider.main import main; sys.exit(main())")

    def aider_base_cmd(self):
        """Команда запуска Aider: через его же Python, с отключёнными упоминаниями файлов."""
        parts = self.a.aider_cmd.split()
        if self.a.allow_mentions or len(parts) != 1:
            return parts
        exe = shutil.which(parts[0])
        try:
            first = Path(exe).read_text(errors="ignore").split("\n", 1)[0] if exe else ""
        except OSError:
            first = ""
        python = first[2:].strip() if first.startswith("#!") else ""
        if not python or " " in python or not Path(python).is_file():
            if not getattr(self, "_mentions_warned", False):
                log("  не нашёл Python Aider — упоминания файлов не отключены")
                self._mentions_warned = True
            return parts
        return [python, "-c", self.NO_MENTIONS]

    def _run_aider_once(self, task, message: str, tag: str) -> bool:
        msg_file = unique_path(self.logs / f"task-{task['id']}-{tag}.md")
        msg_file.write_text(message, encoding="utf-8")
        cmd = self.aider_base_cmd() + [
            "--model", f"openai/{self.a.local_model}",
            "--openai-api-base", self.a.local_base,
            "--openai-api-key", "local",
            "--message-file", str(msg_file),
            "--yes-always", "--auto-commits",
            "--no-show-model-warnings", "--no-check-update",
            "--no-pretty", "--no-stream",
            "--no-suggest-shell-commands",  # агент не запускает команды в терминале сам
            "--no-show-release-notes",      # не открывать браузер с описанием версии
            "--analytics-disable",          # без вопроса про сбор статистики
            "--no-detect-urls",             # не скачивать страницы по ссылкам из задачи
            "--no-gitignore",
            "--edit-format", self.a.edit_format,
            "--model-metadata-file", str(self.model_metadata()),
            "--model-settings-file", str(self.model_settings()),
        ]
        if self.a.test:
            cmd += ["--auto-test", "--test-cmd", self.a.test]
        if self.a.aider_args:
            cmd += self.a.aider_args.split()
        files = [f for f in task.get("files", []) if f and not f.startswith("/") and ".." not in f]
        for f in self.context_files(task, files):
            cmd += ["--read", f]
        cmd += files

        aider_log = msg_file.with_name(msg_file.name[:-3] + ".aider.log")
        log(f"  Aider ({tag})... ход работы: tail -f {aider_log}")
        with aider_log.open("w", encoding="utf-8") as f:   # пишется по ходу, а не в конце
            try:
                p = subprocess.run(cmd, cwd=self.repo, timeout=self.a.aider_timeout,
                               stdout=f, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                               text=True, env={**os.environ, "PYTHONUNBUFFERED": "1"})
                if p.returncode != 0:
                    log(f"  Aider завершился с кодом {p.returncode} — подробности в логе выше")
            except subprocess.TimeoutExpired:
                f.write(f"\nTIMEOUT: aider работал дольше {self.a.aider_timeout} с\n")
                log(f"  Aider остановлен по таймауту ({self.a.aider_timeout // 60} мин)")
        log_text = aider_log.read_text(encoding="utf-8", errors="ignore")
        overflow = "token limit for" in log_text
        if overflow:
            log("  ВНИМАНИЕ: запрос не влез в контекст модели")
        # Новые файлы задачи (например, тесты) Aider иногда оставляет вне git: тогда они не
        # попадают ни в diff для рецензента, ни в откат, и мешают следующим задачам.
        tracked = set(git(self.repo, "ls-files", check=False).splitlines())
        fresh = [f for f in files if f not in tracked and (self.repo / f).is_file()]
        if fresh:
            git(self.repo, "add", "--", *fresh)
            git(self.repo, "commit", "-q", "-m", f"autopilot: задача {task['id']} ({tag}), новые файлы",
                check=False)
        self.remove_junk_files(task)
        # uv.lock создаёт uv при запуске тестов, а не Aider — фиксируем его сами
        if (self.repo / "uv.lock").exists():
            git(self.repo, "add", "uv.lock")
        # на случай, если что-то осталось незакоммиченным
        if git(self.repo, "status", "--porcelain", "--untracked-files=no"):
            git(self.repo, "add", "-u")
            git(self.repo, "commit", "-m", f"autopilot: задача {task['id']} ({tag}), остаток", check=False)
        return overflow

    def run_tests(self):
        if not self.a.test:
            return 0, "(команда тестов не задана)"
        try:
            p = run(self.a.test, cwd=self.repo, timeout=self.a.test_timeout)
            return p.returncode, p.stdout + p.stderr
        except subprocess.TimeoutExpired:
            return 124, f"TIMEOUT: тесты дольше {self.a.test_timeout} с"

    # --- одна задача
    JUNK_CHARS = set(" $<>:'\"`|*?")

    def remove_junk_files(self, task):
        """Удаляет файлы, которые Aider создал по ошибке.

        В режиме whole Aider считает строку перед блоком кода именем файла. Если модель пишет
        README с примерами команд, появляются файлы «python pconv.py -h», «15.0 бар» и т.п.
        Сам Aider удалять файлы не умеет, поэтому чистим здесь.
        """
        start = task.get("start_commit") or "HEAD"
        added = git(self.repo, "diff", "--name-only", "--diff-filter=A", "-z", start, "HEAD",
                    check=False).split("\0")
        planned = set(task.get("files", []))
        junk = []
        for f in filter(None, added):
            if f in planned:
                continue
            name = f.rsplit("/", 1)[-1]
            if (set(name) & self.JUNK_CHARS) or not re.search(r"[A-Za-z0-9_]", name):
                junk.append(f)
        if junk:
            git(self.repo, "rm", "-q", "-f", "--", *junk)
            git(self.repo, "commit", "-q", "-m",
                "autopilot: удалены файлы, созданные Aider по ошибке", check=False)
            log("  удалены ошибочно созданные файлы: " + ", ".join(repr(j) for j in junk))

    def fail_task(self, plan, task, green=False):
        """Задача не доведена: её код откатывается, попытка остаётся в отдельной ветке.

        Без отката следующие задачи начинались с красными тестами, рецензент отправлял их на
        доработку, а исполнитель «чинил» чужие файлы (так в фазе 4 провалилось 10 задач подряд).
        Если тесты зелёные и файлы задачи на месте, код остаётся (статус remarks): претензия
        рецензента бывает к мелочи (фаза 3.1, задача 4), а рабочий код нужен следующим задачам.
        """
        if green and not self.a.rollback_green:
            task["status"] = "remarks"
            self.save(plan)
            log("  тесты зелёные — код оставлен; замечание рецензента — в report.md")
            return
        task["status"] = "needs_human"
        start = task.get("start_commit")
        head = git(self.repo, "rev-parse", "HEAD")
        if self.a.keep_failed or not start or head == start:
            self.save(plan)
            return
        created = git(self.repo, "diff", "--name-only", "--diff-filter=A", start, head,
                      check=False).splitlines()
        existing = set(git(self.repo, "branch", "--format=%(refname:short)").splitlines())
        name, n = f"{self.branch}-z{task['id']}", 2
        while name in existing:
            name, n = f"{self.branch}-z{task['id']}-{n}", n + 1
        git(self.repo, "branch", name, head)
        git(self.repo, "reset", "-q", "--hard", start)
        task["failed_branch"] = name
        task["failed_files"] = sorted(set(created) | {f for f in task.get("files", [])
                                                      if not (self.repo / f).exists()})
        self.save(plan)
        log(f"  код задачи откатан; попытка сохранена в ветке {name}")

    def blocked_by(self, plan, task):
        """Номер откатанной задачи, файлы которой нужны этой (в files или read), или None."""
        needed = set(task.get("files", [])) | set(task.get("read", []))
        for other in plan["tasks"]:
            if other is task or other.get("status") != "needs_human":
                continue
            missing = {f for f in other.get("failed_files", []) if not (self.repo / f).exists()}
            if needed & missing:
                return other["id"]
        return None

    def do_task(self, plan, task, resumed=False):
        log(f"Задача {task['id']}: {task['title']}")
        start = git(self.repo, "rev-parse", "HEAD")
        task["start_commit"] = task.get("start_commit") or start

        t = self.t
        message = f"{task['prompt']}\n\n{t['acceptance']}: {task.get('acceptance', '')}\n\n{t['rules']}"
        has_code = bool(review_diff(self.repo, task["start_commit"]))
        if resumed and has_code and task.get("last_fix"):
            # продолжение после --resume: код уже есть, доделываем по последнему замечанию
            log("  продолжаю с последнего замечания рецензента")
            self.run_aider(task, t["rework"].format(title=task["title"]) + f"\n\n{task['last_fix']}",
                           "resume")
        elif resumed and has_code:
            # замечания не сохранены (план старой версии) — сначала свежее ревью уже написанного
            log("  код задачи уже есть — сначала ревью, без повторного написания")
        elif task.get("last_fix") and not has_code:
            # повторный прогон откатанной задачи: начинаем заново, но с замечанием рецензента
            self.run_aider(task, f"{message}\n\n{t['previous']}\n{task['last_fix']}", "main")
        else:
            self.run_aider(task, message, "main")

        while True:
            code, test_out = self.run_tests()
            if (self.repo / "uv.lock").exists() and git(self.repo, "status", "--porcelain", "--", "uv.lock"):
                git(self.repo, "add", "uv.lock")
                git(self.repo, "commit", "-q", "-m", "autopilot: uv.lock", check=False)
            diff = review_diff(self.repo, task["start_commit"])
            if not diff.strip():
                # правок нет — рецензента не зовём (это деньги), сразу повторяем с жёстким указанием
                log("  правок нет — повторяю без ревью")
                if task["attempts"] >= self.a.max_fix:
                    self.fail_task(plan, task)
                    log(f"  задача {task['id']} не доведена: модель не внесла правок")
                    return False
                task["attempts"] += 1
                self.save(plan)
                names = ", ".join(task.get("files", []))
                self.run_aider(task, t["no_edits"].format(names=names) + "\n\n" + message,
                               f"fix{task['attempts']}")
                continue
            missing = [f for f in task.get("files", [])
                       if not (self.repo / f).is_file() or (self.repo / f).stat().st_size == 0
                       or not git(self.repo, "ls-files", "--", f, check=False)]
            if missing:
                log("  файлы задачи не созданы, пусты или не в git: " + ", ".join(missing))
            log(f"  тесты: {'OK' if code == 0 else f'код {code}'}; diff {len(diff)} символов; ревью...")

            user = (f"# {t['task']}\n{task['title']}\n\n{task['prompt']}\n\n"
                    f"{t['acceptance']}: {task.get('acceptance', '')}\n\n"
                    + (f"# {t['missing']}: {', '.join(missing)}\n\n" if missing else "") +
                    f"# {t['diff']}\n```diff\n{diff}\n```\n\n"
                    f"# {t['tests'].format(cmd=self.a.test, code=code)}\n"
                    f"```\n{tail(test_out, MAX_TEST_CHARS)}\n```")
            review = self.cloud.ask_json(t["reviewer"], user, max_tokens=self.a.cloud_max_tokens // 2)
            verdict = str(review.get("verdict", "fix")).lower()
            task["last_review"] = review.get("summary", "")
            log(f"  ревью: {verdict} — {task['last_review']}")
            log(f"  полный ответ рецензента: {self.cloud.last_log}")

            if task["attempts"] >= self.a.max_fix and verdict != "ok":
                task["last_fix"] = review.get("fix_prompt") or task.get("last_fix")
            if verdict == "ok" and (code == 0 or not self.a.test):
                task["status"] = "done"
                task.pop("last_fix", None)
                self.save(plan)
                return True

            if task["attempts"] >= self.a.max_fix:
                log(f"  задача {task['id']} не доведена за {self.a.max_fix} исправлений — нужен человек")
                self.fail_task(plan, task, green=(code == 0 and bool(self.a.test) and not missing))
                return False

            task["attempts"] += 1
            self.save(plan)
            fix = review.get("fix_prompt") or t["default_fix"]
            task["last_fix"] = fix
            fix_msg = (t["rework"].format(title=task["title"]) + f"\n\n{fix}\n\n"
                       + t["test_output"].format(code=code) + f"\n```\n{tail(test_out, 3000)}\n```")
            self.run_aider(task, fix_msg, f"fix{task['attempts']}")

    # --- весь прогон
    def run_all(self):
        self.prepare()
        plan = self.make_plan()
        for task in plan["tasks"]:
            if task.get("status") in ("done", "remarks"):
                continue   # remarks: код с зелёными тестами оставлен, замечание — в report.md
            resumed = task.get("status") in ("needs_human", "blocked")
            if resumed:
                task["status"], task["attempts"] = "todo", 0  # при --resume пробуем заново
                task.pop("context_scale", None)
                task.pop("failed_branch", None)
                # начинаем от текущего состояния ветки: код задачи откатан (или его не было),
                # а после неё прошли другие задачи — их коммиты не её diff (фаза 4.1: задача 6
                # при --resume получила на ревью код задачи 7), и повторный откат их бы стёр
                task.pop("start_commit", None)
            blocker = self.blocked_by(plan, task)
            if blocker is not None:
                task["status"] = "blocked"
                task["last_review"] = f"пропущена: нужны файлы задачи {blocker}, она откатана"
                self.save(plan)
                log(f"Задача {task['id']}: {task['title']} — пропущена, нужны файлы задачи {blocker}")
                continue
            ok = self.do_task(plan, task, resumed)
            if not ok and self.a.stop_on_fail:
                log("Остановка (--stop-on-fail). Поправьте вручную и запустите с --resume.")
                break
        self.report(plan)

    def report(self, plan):
        lines = [f"# Отчёт autopilot — {dt.datetime.now():%Y-%m-%d %H:%M}", "",
                 f"Ветка: `{git(self.repo, 'rev-parse', '--abbrev-ref', 'HEAD')}`", "",
                 "| # | Задача | Статус | Исправлений | Комментарий рецензента |",
                 "|---|---|---|---|---|"]
        for t in plan["tasks"]:
            lines.append(f"| {t['id']} | {t['title']} | {t.get('status')} | {t.get('attempts', 0)} | "
                         f"{(t.get('last_review') or '').replace('|', '/')} |")
        for c in {id(x): x for x in (self.planner, self.cloud) if x}.values():
            lines += ["", f"Облако {c.tag} ({c.model}): запросов {c.calls}; токенов вход/выход: "
                          f"{c.tokens_in}/{c.tokens_out}"]
        remarks = [t for t in plan["tasks"] if t.get("status") == "remarks"]
        if remarks:
            lines += ["", "Код оставлен при зелёных тестах, но рецензент не принял — проверить:"]
            lines += [f"- {t['id']}: {(t.get('last_fix') or t.get('last_review') or '').strip()[:600]}"
                      for t in remarks]
        failed = [t for t in plan["tasks"] if t.get("failed_branch")]
        if failed:
            lines += ["", "Откатанные задачи (попытки сохранены в ветках):"]
            lines += [f"- {t['id']}: `{t['failed_branch']}`" for t in failed]
        lines += ["",
                  "Посмотреть изменения: `git log --stat` и `git diff <исходная ветка>`."]
        path = self.state / "report.md"
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        shutil.copy(path, self.logs / "report.md")
        shutil.copy(self.plan_path, self.logs / "plan.json")
        done = sum(t.get("status") == "done" for t in plan["tasks"])
        log(f"Готово: {done}/{len(plan['tasks'])} задач. Отчёт: {path}")
        branch = git(self.repo, "rev-parse", "--abbrev-ref", "HEAD")
        if done == len(plan["tasks"]):
            log("Дальше: проверьте отчёт и тесты, затем слейте результат в main (до следующей фазы!):")
            log(f"    cd {self.repo} && git checkout main && git merge {branch}")
        else:
            log("Не все задачи готовы: доделайте вручную в этой ветке или запустите с --resume, "
                f"потом слейте в main: git checkout main && git merge {branch}")


def main():
    ap = argparse.ArgumentParser(description="Облако планирует и ревьюит, локальная модель пишет код через Aider.")
    ap.add_argument("--spec", required=True, help="файл с ТЗ (markdown/txt)")
    ap.add_argument("--repo", default=".", help="папка проекта (git-репозиторий)")
    ap.add_argument("--test", default="", help='команда проверки, напр. "pytest -q"')
    ap.add_argument("--local-base", default=os.environ.get("LOCAL_BASE", "http://localhost:1234/v1"),
                    help="API локальной модели (LM Studio: :1234, llama-server: :8080)")
    ap.add_argument("--local-model", default=os.environ.get("LOCAL_MODEL", "auto"),
                    help="имя модели на локальном сервере (auto — взять загруженную)")
    ap.add_argument("--cloud-base", default=os.environ.get("CLOUD_BASE", "https://api.ofox.ai/v1"))
    ap.add_argument("--cloud-model", default=os.environ.get("CLOUD_MODEL", "anthropic/claude-sonnet-5.5"),
                    help="модель для ревью задач (и для плана, если --plan-model не задан)")
    ap.add_argument("--plan-model", default=os.environ.get("PLAN_MODEL", ""),
                    help="отдельная модель для плана, напр. anthropic/claude-opus-5.5")
    ap.add_argument("--cloud-max-tokens", type=int, default=16000,
                    help="лимит ответа облака на ревью — половина этого числа, без учёта рассуждения")
    ap.add_argument("--plan-max-tokens", type=int, default=int(os.environ.get("PLAN_MAX_TOKENS", "32000")),
                    help="лимит ответа облака на план, без учёта рассуждения; при обрыве один раз удваивается")
    ap.add_argument("--cloud-reasoning", type=int, default=int(os.environ.get("CLOUD_REASONING", "4000")),
                    help="запас лимита ответа облака под рассуждение, токенов (сверх ответа)")
    ap.add_argument("--cloud-effort", default=os.environ.get("CLOUD_EFFORT", "low"),
                    choices=["", "low", "medium", "high"],
                    help="усилие рассуждения облака; пусто — не передавать")
    ap.add_argument("--prompt-lang", choices=sorted(PROMPTS), default=os.environ.get("PROMPT_LANG", "en"),
                    help="язык, на котором облако и локальная модель общаются между собой "
                         "(en — меньше токенов; консоль и отчёт всё равно по-русски)")
    ap.add_argument("--max-fix", type=int, default=2, help="сколько раз пробовать исправить задачу")
    ap.add_argument("--approve-plan", action="store_true", help="пауза после плана для проверки")
    ap.add_argument("--resume", action="store_true", help="продолжить прерванный прогон")
    ap.add_argument("--stop-on-fail", action="store_true", help="остановиться на первой проваленной задаче")
    ap.add_argument("--keep-failed", action="store_true",
                    help="не откатывать код задачи, которая не прошла (как было до 21.12.2026)")
    ap.add_argument("--aider-cmd", default="aider")
    ap.add_argument("--edit-format", default=os.environ.get("EDIT_FORMAT", "diff"),
                    help="как Aider вносит правки: diff (только изменённые куски, быстрее) или whole (файл целиком)")
    ap.add_argument("--aider-args", default="", help='доп. флаги aider, напр. "--edit-format whole"')
    ap.add_argument("--aider-timeout", type=int, default=1800)
    ap.add_argument("--rollback-green", action="store_true",
                    help="откатывать недоведённую задачу и при зелёных тестах (по умолчанию код остаётся)")
    ap.add_argument("--allow-mentions", action="store_true",
                    help="не отключать в Aider добавление упомянутых в ответе файлов")
    ap.add_argument("--local-context", type=int, default=int(os.environ.get("LOCAL_CONTEXT", "32768")),
                    help="размер контекста локальной модели (как Context в LM Studio)")
    ap.add_argument("--local-max-tokens", type=int, default=16000,
                    help="предел длины одного ответа локальной модели в токенах")
    ap.add_argument("--context-chars", type=int, default=0,
                    help="бюджет файлов задачи и «только для чтения» в байтах; 0 — считать от "
                         "--local-context (при 49152 токенах около 93 КБ)")
    ap.add_argument("--test-timeout", type=int, default=600)
    Autopilot(ap.parse_args()).run_all()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        log("Прервано. Продолжить: тот же запуск с --resume")
    except RuntimeError as e:
        log(f"Остановлено: {e}")
        log("Логи запросов: .autopilot/logs/. После исправления — тот же запуск с --resume")
        sys.exit(1)

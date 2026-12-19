# Аварийная памятка: проект tender-analyzer + автопилот

Состояние на 19.12.2026 (после фазы 2). Этот файл нужен на случай, когда пропал доступ к чату, облачному
сервису, модели или компьютеру. В нём нет паролей и ключей, и их сюда не вписывать.

Храни копии файла в трёх местах: на компьютере, на флешке и в почте или облаке (это можно:
секретов в нём нет).

---

## 1. Что это за проект (если объяснять с нуля новому помощнику)

Программа для тендерного отдела. Берёт пакет конкурсной документации (ПСД/ТЗ: PDF, сканы,
Excel, DOC/DOCX) и извлекает перечень оборудования и материалов в формате листа «Мат» книги
«Расчет…». Потом подбирает цены и аналоги.

Готовая программа работает только локально: документы энергообъектов в облако не уходят.

Код пишет локальная модель Qwen через автопилот: облако составляет план и проверяет, Qwen
через Aider пишет код.

Чтобы быстро ввести в курс любой чат или модель, дай ей:
1. этот файл;
2. памятку `00-handoff.md` (последняя версия);
3. ТЗ текущей фазы (`spec_phaseN.md`);
4. по необходимости — `autopilot.py` и архив папки `.autopilot`.

---

## 2. Где что лежит

| Что | Где | В git / на GitHub? | Важность |
|---|---|---|---|
| Код проекта | `~/projects/tender-analyzer` (src/tender, tests, legacy) | да | ★★★ |
| Копия кода вне дома | приватный репозиторий https://github.com/Awex1337/tender-analyzer | — | ★★★ |
| ТЗ фаз 1–7 | корень проекта: `spec_phase1.md` … `spec_phase7.md` | да | ★★★ |
| Автопилот (рабочий) | `~/autopilot/autopilot.py` (прошлая версия: `autopilot.py.bak`) | нет | ★★★ |
| Автопилот (копия) | `~/projects/tender-analyzer/tools/autopilot.py` | да | ★★ |
| Этот файл и памятка для нового чата | `~/projects/tender-analyzer/docs/` (см. ниже) | да | ★★★ |
| План, отчёт, логи автопилота | `~/projects/tender-analyzer/.autopilot/` (скрытая, Ctrl+H) | нет, исключена из git | ★★ |
| Логи фазы 1 и фазы 2 | архивы `phase1-logs.zip` и `~/autopilot-logs-phase2.tar.gz` | нет | ★ |
| Тендерные документы | `~/tender-data/tenders/{severnaya,pervomaisky,liski}/raw` | нет, и никогда | ★★★ |
| Эталоны (книги «Расчет…xlsx») | рядом с raw в каждой папке тендера | нет | ★★★ |
| Опись после `tender ingest` | `~/tender-data/work/<тендер>/inventory.json` | нет (пересоздаётся) | ★ |
| Модель Qwen4-35B-A3B | папка моделей LM Studio (LM Studio → My Models) | нет | ★ (скачивается заново) |
| Инструкция (Claude) | https://claude.ai/artifact/EMN9sVLKcJGm2W1XMP5JTB | — | ★★ |
| План работ, лист «Метрики» (Claude) | https://claude.ai/artifact/8qk4zaZKG54RQSXtGLvP27 | — | ★★ |

**Этот файл и памятку `00-handoff.md` храни в проекте** — тогда они попадают на GitHub
вместе с кодом (секретов в них нет):

```
mkdir -p ~/projects/tender-analyzer/docs
```

```
cp ~/Загрузки/RECOVERY-tender-analyzer.md ~/Загрузки/00-handoff.md ~/projects/tender-analyzer/docs/
```

```
cd ~/projects/tender-analyzer && git add docs && git commit -m "docs: аварийная памятка и handoff" && git push
```

**После каждого обновления автопилота** обнови копию в проекте:

```
cp ~/autopilot/autopilot.py ~/projects/tender-analyzer/tools/autopilot.py
```

```
cd ~/projects/tender-analyzer && git add tools && git commit -m "tools: обновлён автопилот" && git push
```

**Инструкция и план работ живут только в claude.ai.** Пока доступ есть, открой обе ссылки,
скачай документы (Инструкция → Word или PDF, План → Excel) и положи в `docs/` проекта.

---

## 3. Состояние проекта

- **Фаза 1** (main): schema, normalize, gold (лист «Мат»), legacy_io, evaluate, cli
  (`tender gold|legacy|eval`).
- **Фаза 2** (main, 19.12.2026): приём пакета `tender ingest` — распаковка zip/rar (cp866-имена),
  конвертация .doc/.xls через soffice, опись `inventory.json`, дубли, книга расчёта в raw,
  признаки PDF (сканы, кракозябры, страницы без кириллицы → OCR), тип документа по 12 правилам.
  Всего тестов: 232. Python закреплён на 3.12 (`.python-version`).
- **Проверка на трёх тендерах** (релевантных документов): Лиски 7 из 8, Первомайский 15 из 21,
  Северная 6 из 31. Разметка совпала с таблицей п. 5 ТЗ фазы 2 после правки правил
  (коммит «fix(ingest): чертежи с кодом раздела без тома…»).
- **Эталоны:** 140 позиций (Северная), 117 (Первомайский), 25 (Лиски).
- **Старая система на Северной:** лучший прогон нашёл 95% позиций, последний (14.07) — 69%.
- **Дальше — фаза 3** (таблицы: клиент LLM, ВОР Excel, таблицы DOCX; цель recall ≥ 60–70%).
- **Перед фазой 3 решить:**
  1. какой моделью сама программа будет извлекать позиции (пока предполагается та же Qwen4);
  2. перегрузку контекста Qwen: в фазе 2 на задачах 6 и 8 разговор Aider вырастал до 33–37 тыс.
     токенов при лимите ~25 тыс. Вариант — Context 49152 в LM Studio и `--local-context 49152`,
     если модель загрузится и скорость не упадёт сильно.
- **Особенность тестовых тендеров:** у части PDF (схемы Лисок, разделы ПД Северной) текстовый
  слой без русских букв — такие страницы опись отдаёт на OCR как сканы (фаза 4).

---

## 4. Что делать, если пропал доступ

### 4.1. Нет доступа к claude.ai (лимит, аккаунт, сбой)

- Автопилот от claude.ai не зависит: он ходит в облако через ofox.ai по своему ключу.
  Работа продолжается.
- Для планирования и проверок подойдёт любой другой чат с моделью. Дай ему материалы из п. 1.
- Инструкция и план работ без доступа недоступны. Поэтому их надо экспортировать заранее
  (см. п. 2).

### 4.2. Не работает ofox.ai или кончились деньги/ключ

Автопилот работает с любым OpenAI-совместимым сервисом: адрес, модели и ключ задаются при
запуске. Ключ читается из переменной `OFOX_API_KEY` (а если её нет — из `CLOUD_API_KEY`).
Имя переменной не привязано к ofox: новый ключ кладётся в ту же `OFOX_API_KEY`.

1. Зарегистрируйся в другом сервисе с OpenAI-совместимым API (агрегатор моделей или API
   самого разработчика модели). В его документации найди адрес API (обычно оканчивается на `/v1`)
   и точные имена моделей.
2. Положи ключ в переменную (сам ключ никуда не присылать). Это действует до закрытия терминала;
чтобы навсегда, поправь строку с OFOX_API_KEY в `~/.bashrc`:

```
export OFOX_API_KEY=ключ_нового_сервиса
```

3. Запусти автопилот с новыми адресом и моделями (всё одной строкой):

```
systemd-inhibit --what=sleep:idle python3 ~/autopilot/autopilot.py --spec spec_phaseN.md --test "uv run pytest -q" --approve-plan --cloud-base АДРЕС_API --plan-model ИМЯ_СИЛЬНОЙ_МОДЕЛИ --cloud-model ИМЯ_МОДЕЛИ_ДЛЯ_РЕВЬЮ
```

Если имя модели указано с ошибкой, автопилот остановится и покажет похожие имена. Если сервис
не поддерживает параметр рассуждения, автопилот сам его отключит. Можно и заранее: `--cloud-reasoning 0`.

**Совсем без облака (крайний случай):** план и ревью может делать та же Qwen. Качество будет
заметно хуже, поэтому план обязательно проверять вручную.

```
python3 ~/autopilot/autopilot.py --spec spec_phaseN.md --test "uv run pytest -q" --approve-plan --cloud-base http://localhost:1234/v1 --plan-model qwen4-35b-a3b --cloud-model qwen4-35b-a3b --cloud-reasoning 0
```

Ключ всё равно должен быть задан, но LM Studio его не проверяет: подойдёт `export OFOX_API_KEY=local`
(только в этом терминале). Точное имя модели покажет LM Studio или автопилот в первой строке.

### 4.3. LM Studio сломалась, обновилась или сбросила настройки

Настройки, при которых всё работает:
- модель **Qwen4-35B-A3B**, сборка **unsloth UD-IQ4_XS** (скачать заново: поиск в LM Studio по
  «Qwen4-35B-A3B unsloth», файл с IQ4_XS);
- Context **32768**; GPU offload **максимум**; **20 MoE-слоёв на CPU**;
- Enable Thinking **ВЫКЛ**: если ответы снова идут с блоком «Thinking» и по 10 минут, причина в нём;
- Limit Response Length **выкл** (лимит 16000 задаёт автопилот); Repeat Penalty **выкл**;
- Context Overflow = **Stop at Limit**;
- сервер включён (вкладка Developer), адрес `http://localhost:1234/v1`; скорость около 28 ток/с.

Если LM Studio не работает совсем, подойдёт любой локальный сервер с OpenAI-совместимым API,
например llama-server (llama.cpp, обычно порт 8080):

```
python3 ~/autopilot/autopilot.py ... --local-base http://localhost:8080/v1
```

### 4.4. Пропал или сломался Aider, uv, Python

Aider не ставится обычным `pipx install aider-chat` на свежий Python (3.13+): ему нужен Python 3.12.
Ставить так (как при первой установке):

```
pipx install aider-install
```

```
aider-install
```

Запасной способ, если первый не сработал:

```
uv tool install --python 3.12 aider-chat
```

Проверка: `aider --version` (была 0.86.2).

```
pipx install uv
```

```
cd ~/projects/tender-analyzer && uv sync
```

```
cd ~/projects/tender-analyzer && uv run pytest -q
```

Тесты зелёные — окружение восстановлено. Программы для фазы 2:

```
sudo apt install libreoffice unar
```

### 4.5. Умер компьютер или диск

Порядок восстановления на новой машине:
1. Поставить Ubuntu, затем `sudo apt install git python3 pipx libreoffice unar`.
2. Поставить uv и Aider (п. 4.4), LM Studio и модель (п. 4.3).
3. Восстановить код с GitHub (сначала `sudo apt install gh` и `gh auth login`, см. п. 6.1):

```
gh repo clone Awex1337/tender-analyzer ~/projects/tender-analyzer
```

Или с флешки, если делал копию туда:

```
git clone /media/$USER/ФЛЕШКА/backup/tender-analyzer.bundle ~/projects/tender-analyzer
```

После клонирования может быть открыта не main. Перейди в main:

```
git -C ~/projects/tender-analyzer checkout main
```

Остальные ветки видны как `origin/autopilot/...` (`git branch -a`). Открыть любую:
`git checkout autopilot/<дата>`.

4. Вернуть с флешки `~/autopilot/` и `~/tender-data/`.
5. Настроить git (без этого коммиты не делаются):

```
git config --global user.name "Awex1337"
```

```
git config --global user.email "твоя_почта"
```

```
git config --global init.defaultBranch main
```

6. Вернуть переменные в `~/.bashrc` (открыть: `nano ~/.bashrc`, дописать в конец, сохранить, затем `source ~/.bashrc`):

```
export OFOX_API_KEY=ключ
export CLOUD_MODEL=anthropic/claude-sonnet-5.5
export PLAN_MODEL=anthropic/claude-opus-5.5
```

Ключ берётся в личном кабинете ofox.ai, в этот файл его не вписывать.

7. Проверить тесты (п. 4.4).

Без резервной копии восстановить код нельзя. Восстановимы только ТЗ (они есть в архивах и
в чатах) и сами документы тендеров (из исходных источников).

### 4.6. Что-то не так с git: потерялась ветка, неудачный merge

Посмотреть все ветки и историю:

```
git -C ~/projects/tender-analyzer branch -a
```

```
git -C ~/projects/tender-analyzer log --oneline --graph --all -30
```

Ветки `autopilot/<дата>` автопилот сам не удаляет, так что вся история прогонов остаётся.

Найти «потерянный» коммит (git помнит всё примерно 90 дней):

```
git -C ~/projects/tender-analyzer reflog -30
```

Отменить merge, сделанный только что, если после него ничего не делал. Это стирает
незакоммиченные изменения, поэтому сначала проверь `git status`:

```
cd ~/projects/tender-analyzer && git reset --hard ORIG_HEAD
```

### 4.7. Автопилот остановился посреди прогона

- Продолжить: та же команда запуска плюс `--resume`. Автопилот сам вернётся в свою ветку и
  доделает задачи по последнему замечанию рецензента.
- Задача в статусе `needs_human` — смотри замечание в report.md, поправь руками или дай `--resume`.
- «ответ обрезан» дважды — подними лимит: `--plan-max-tokens 48000` (план) или
  `--cloud-max-tokens 24000` (ревью).
- Не сливай ветку в main, пока не все задачи в статусе done.
- Если новая версия автопилота ведёт себя странно, верни старую:

```
cp ~/autopilot/autopilot.py.bak ~/autopilot/autopilot.py
```

Или переключи общение моделей обратно на русский флагом `--prompt-lang ru`.

---

## 5. Как что-то найти

| Ищу | Где |
|---|---|
| Папка логов прогона | `.autopilot/logs/autopilot_<дата>/` — у каждого прогона своя (с версии автопилота от 19.12.2026) |
| Весь вывод консоли прогона | `.autopilot/logs/autopilot_<дата>/console.log` |
| Полный ответ планировщика (запрос + ответ) | `…/plan-NNN.md` |
| Полный ответ рецензента | `…/review-NNN.md` (или `cloud-NNN.md`) |
| Что именно ушло Qwen в задаче | `…/task-<номер>-<main/fix1/resume>.md` (повторы при --resume: `-2`, `-3`) |
| Ход работы Qwen | `…/task-<номер>-*.aider.log` (`tail -f` по ходу) |
| Попытки починки JSON | `…/repaired-NNN.md` |
| Текущий план и статусы задач | `.autopilot/plan.json` (копия в конце прогона — в папке прогона) |
| Итог прогона | `.autopilot/report.md` (копия — в папке прогона) |
| Логи фаз 1 и 2 (до новой схемы) | лежат вперемешку в `.autopilot/logs/`; копии — архивы из п. 2 |
| Что поменялось в коде | `git log --stat`, `git diff main` |
| Старый код и старый промт | `~/projects/tender-analyzer/legacy/` (system_prompt.txt, parsers/) |
| Эталонные позиции | книги «Расчет…xlsx» рядом с `raw/`, лист «Мат» |
| Сравнение с эталоном | `uv run tender eval ...` |
| Опись документов тендера | `~/tender-data/work/<тендер>/inventory.json` |

Прочитать задания плана в читаемом виде (одной строкой):

```
cd ~/projects/tender-analyzer && python3 -c "import json;[print('=====',t['id'],t['title'],'\n',t['prompt'],'\n--- критерий:',t.get('acceptance',''),'\n') for t in json.load(open('.autopilot/plan.json'))['tasks']]" | less
```

---

## 6. Резервные копии

### 6.1. Код — приватный репозиторий на GitHub (основной способ)

**Подключено 19.12.2026:** репозиторий https://github.com/Awex1337/tender-analyzer (приватный),
вход через `gh` (аккаунт Awex1337, протокол HTTPS). На GitHub уходит только то, что в git: код,
тесты, ТЗ, `tools/`, `docs/`. Документы тендеров (`~/tender-data`) и `.autopilot/` туда не попадают.

**После каждой слитой фазы** — одна команда:

```
git -C ~/projects/tender-analyzer push origin --all
```

`--all` отправляет main и ветки `autopilot/<дата>`. Push можно делать и во время прогона.

Проверить, что всё отправлено (main и все ветки `autopilot/...`):

```
git -C ~/projects/tender-analyzer ls-remote --heads origin
```

**Если git просит пароль или gh «разлогинился»:**

```
gh auth status
```

Если не залогинен — `gh auth login` (GitHub.com → HTTPS → Yes → Login with a web browser,
код вводится в браузере), затем `gh auth setup-git`.

**На новом компьютере:** `sudo apt install gh`, `gh auth login`, затем клонирование из п. 4.5.

**Если push ругается на `GH007` / private email:** на github.com Settings → Emails скопируй адрес
вида `…+Awex1337@users.noreply.github.com` и задай `git config --global user.email "этот_адрес"`.

**Проверка истории** (если когда-нибудь в проект попадёт новый тип файлов — перед push):

```
git -C ~/projects/tender-analyzer log --all --name-only --format="" | sort -u | grep -viE "\.py$|\.md$|\.toml$|\.lock$|\.txt$|\.gitignore$|\.pyc$|\.python-version$|\.patch$"
```

Пустой вывод — посторонних файлов нет. Документ тендера в выводе — не отправлять, разбираться.

### 6.2. То, чего нет в git — флешка (раз в неделю)

Логи и планы автопилота (`.autopilot/`) и документы тендеров на GitHub не попадают. Документы
восстановимы из исходных источников, логи нужны для разбора прогонов. Вставь флешку и посмотри
её путь (обычно `/media/awex/ИМЯ`):

```
ls /media/$USER
```

Дальше вместо `ФЛЕШКА` подставь имя.

Автопилот, его логи и этот файл:

```
mkdir -p /media/$USER/ФЛЕШКА/backup && tar czf /media/$USER/ФЛЕШКА/backup/autopilot-$(date +%F).tar.gz -C ~ autopilot projects/tender-analyzer/.autopilot
```

Документы тендеров и эталоны (по желанию):

```
rsync -a ~/tender-data/ /media/$USER/ФЛЕШКА/backup/tender-data/
```

### 6.3. Код без GitHub (если нет интернета или GitHub недоступен)

Весь репозиторий со всеми ветками одним файлом:

```
git -C ~/projects/tender-analyzer bundle create /media/$USER/ФЛЕШКА/backup/tender-analyzer.bundle --all
```

Проверить, что копия целая (в выводе должна быть строка с «is okay»):

```
git -C ~/projects/tender-analyzer bundle verify /media/$USER/ФЛЕШКА/backup/tender-analyzer.bundle
```

---

## 7. Правила, которые нельзя нарушать

- Реальные тендерные документы не попадают ни в git, ни в облако, ни в тесты. Тесты работают
  только на сгенерированных файлах.
- Готовая программа работает локально, офлайн по умолчанию.
- Ключ облака никому не присылать и в проект не класть.
- После каждого прогона: проверить report.md и `uv run pytest -q`, затем
  `git checkout main && git merge autopilot/<дата>`, затем `git push origin --all`. Делать это до
  следующей фазы и только если все задачи done.
- GitHub-репозиторий только приватный; документы тендеров туда не попадают никогда.
- Перед Enter после плана — проверить plan.json: все ли пункты «Порядка задач» из ТЗ на месте
  и целы ли русские строки ('Мат', ключевые слова, сообщения).
- Команды для терминала давать по одной и одной строкой: ВК портит ссылки и переносы с «\».

---

## 8. Автопилот: что важно знать

Запуск:

```
systemd-inhibit --what=sleep:idle python3 ~/autopilot/autopilot.py --spec spec_phaseN.md --test "uv run pytest -q" --approve-plan
```

Модели по умолчанию: план — `anthropic/claude-opus-5.5` (PLAN_MODEL), ревью —
`anthropic/claude-sonnet-5.5` (CLOUD_MODEL), сервис `https://api.ofox.ai/v1`. Фаза стоит
примерно $0.5–1.5.

Изменения от 19.12.2026 (поверх версии из памятки):
- Обрезанный ответ облака больше не «чинит» Qwen: автопилот один раз повторяет запрос с
  удвоенным лимитом, при повторном обрыве останавливается.
- У плана отдельный лимит `--plan-max-tokens` (32000), у ревью — половина `--cloud-max-tokens` (8000).
- Починка JSON отклоняется, если Qwen дописала или выкинула текст (проверка по числу букв).
- Если в плане меньше задач, чем в разделе «Порядок задач» ТЗ, перед Enter выводится предупреждение.
- Модели общаются на английском (`--prompt-lang en`, вернуть русский — `--prompt-lang ru`).
  Названия задач, замечания рецензента, консоль и report.md остаются по-русски.
- У каждого прогона своя папка логов `.autopilot/logs/autopilot_<дата>/` с `console.log`;
  `--resume` пишет туда же и ничего не перезаписывает.
- Пауза `--approve-plan` осталась: перед Enter проверять plan.json (п. 7).

Полный список исправлений прошлых прогонов — в памятке `00-handoff.md`.

# Технический отчет по проекту MyProject

## 1. Структура данных (JSON Schema)

### 1.1 Формат данных от LLM

LLM возвращает данные в формате **JSON-массива словарей** (list of dicts). Каждая позиция оборудования/материалов представлена объектом со следующими полями:

```json
{
  "наименование": "string",
  "марка": "string", 
  "гост": "string",
  "характеристики": "string",
  "количество": "string",
  "ед_изм": "string",
  "тип": "основное_оборудование" | "расходный_материал",
  "примечание": "string"
}
```

**Ключевые особенности:**
- Все ключи написаны **на русском языке** (кириллицей)
- Поле `тип` принимает строго одно из двух значений: `"основное_оборудование"` или `"расходный_материал"`
- Поля могут быть пустыми строками, если информация отсутствует в исходном тексте
- Поле `количество` хранится как строка (не число)

### 1.2 Формат данных в extract_step()

Функция `extract_step()` возвращает словарь с другой структурой:

```python
{
    "content": str,           # извлеченный текст из файла
    "metadata": {
        "path": str,          # путь к исходному файлу
        "format": str         # расширение файла (без точки)
    },
    "parser": str             # имя использованного парсера
}
```

---

## 2. Логика работы pipeline.py с LLM

### 2.1 Системный промпт

Системный промпт загружается функцией `_load_system_prompt()` (строки 341-374) и содержит подробную инструкцию для LLM. Вот его структура:

```python
default_prompt = (
    "### РОЛЬ\nТы — специалист по анализу проектно-сметной документации (ПСД) и технических заданий (ТЗ) в энергетической отрасли...\n\n"
    "### ОСНОВНЫЕ ОПРЕДЕЛЕНИЯ\n1. **Основное оборудование** — крупные, дорогостоящие, функционально значимые единицы...\n2. **Расходные материалы** — вспомогательные изделия...\n\n"
    "### ВХОДНЫЕ ДАННЫЕ\nТебе будет передан текст, извлечённый из проектного документа...\n\n"
    "### ЗАДАЧА (строго по шагам)\n\n#### Шаг 1. Извлечение позиций...\n#### Шаг 2. Классификация...\n#### Шаг 3. Формирование вывода...\n\n"
    "### ПРИМЕРЫ\n\n**Входной текст:**...\n**Выходной JSON:**...\n\n"
    "### ВАЖНЫЕ ПРАВИЛА И ОГРАНИЧЕНИЯ\n1. Строго следуй шагам...\n2. Не пропускай позиции...\n..."
    "### ПОДСКАЗКИ ПО ТИПОВЫМ СИТУАЦИЯМ\n- Если перечислено несколько одинаковых единиц...\n..."
    "### ЗАВЕРШЕНИЕ\nПолучив от пользователя текст, действуй строго по описанной процедуре..."
)
```

**Ключевые требования промпта к LLM:**
1. Извлекать все позиции оборудования/материалов
2. Классифицировать на "основное_оборудование" или "расходный_материал"
3. Возвращать строго JSON-массив с полями на русском языке
4. Не выдумывай данные, оставлять пустые поля если информации нет

### 2.2 Чанкинг текста

Функция `split_text_into_chunks()` (строки 188-249) разбивает текст на части:

```python
def split_text_into_chunks(text: str, system_prompt_tokens: int = 0, 
                           overlap_ratio: float = 0.15, max_tokens: int = 1000) -> list[str]:
```

**Алгоритм:**
1. Вычисляет `available_tokens = MAX_CONTEXT - system_prompt_tokens - RESERVE`
   - `MAX_CONTEXT = 32768` (контекстное окно Qwen2.5-14B)
   - `RESERVE = 400` (резерв для ответа модели)
2. Конвертирует токены в символы: `max_chars = available_tokens * 3`
3. Разбивает текст по словам (`text.split()`)
4. Обеспечивает перекрытие 15% между чанками

**Пример использования:**
```python
chunks = split_text_into_chunks(content, system_prompt_tokens=system_prompt_tokens)
```

### 2.3 Отправка в LLM и обработка ответа

Функция `query_llm()` (строки 377-434) отправляет запрос к локальному серверу LM Studio:

```python
def query_llm(text: str) -> list:
    url = "http://127.0.0.1:1234/v1/chat/completions"
    
    payload = {
        "model": "qwen2.5-14b-instruct",
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": text}
        ],
        "temperature": 0.3
    }
    
    resp = requests.post(url, data=json_module.dumps(payload, ensure_ascii=False).encode('utf-8'),
                         headers={"Content-Type": "application/json; charset=utf-8"}, timeout=300)
    
    response_data = resp.json()
    content = response_data["choices"][0]["message"]["content"]
    return _parse_llm_content(content)
```

**Обработка ответа в `_parse_llm_content()` (строки 324-338):**

```python
def _parse_llm_content(content) -> list:
    if isinstance(content, list):
        return content
    if isinstance(content, dict) and "equipment" in content:
        return content["equipment"]
    if isinstance(content, str):
        # Пытаемся найти JSON-массив через regex
        match = re.search(r'\[.*\]', content, re.DOTALL)
        if match:
            try:
                return json.loads(match.group(0))
            except json.JSONDecodeError:
                pass
    return []
```

**Механизм парсинга:**
1. Если ответ уже список — возвращает как есть
2. Если ответ dict с ключом "equipment" — возвращает `content["equipment"]`
3. Если ответ строка — ищет JSON-массив через regex `\[.*\]` с флагом `re.DOTALL`
4. Извлекает найденный JSON через `json.loads()`
5. При ошибке парсинга возвращает пустой список

---

## 3. Текущая дедупликация и фильтрация

### 3.1 Функция дедупликации

Функция `deduplicate_items()` (строки 286-321):

```python
def deduplicate_items(items: list) -> list:
    seen_keys = set()
    unique_items = []
    
    for item in items:
        if not isinstance(item, dict):
            continue
        
        # Извлекаем ключевые поля (поддерживаем оба языка)
        name = item.get("наименование", item.get("name", "")).strip().lower()
        marka = item.get("марка", item.get("marka", item.get("model", ""))).strip().lower()
        quantity = str(item.get("количество", item.get("quantity", ""))).strip()
        characteristics = str(item.get("характеристики", item.get("characteristics", ""))).strip()[:50].lower()
        
        # Создаём ключ для дедупликации
        key = (name, marka, quantity, characteristics)
        
        if key not in seen_keys:
            seen_keys.add(key)
            unique_items.append(item)
    
    return unique_items
```

**Принцип работы:**
- Сравнивает **комбинацию из 4 полей**: наименование, марка, количество, первые 50 символов характеристик
- Поддерживает **оба языка ключей**: русский (`наименование`, `марка`, etc.) и английский (`name`, `marka`, `model`, etc.)
- Приводит значения к нижнему регистру и удаляет пробелы по краям
- Характеристики сравниваются только первые 50 символов

### 3.2 Фильтрация пустых строк

**В коде НЕТ явной фильтрации пустых строк перед сохранением в Excel.** 

Функция `save_results_to_excel()` (строки 252-283) просто преобразует список словарей в DataFrame:

```python
def save_results_to_excel(items: list, source_file: str, output_dir: str = "test_results") -> str:
    output_path = Path(output_dir)
    output_path.mkdir(parents=True, exist_ok=True)
    
    if items:
        df = pd.DataFrame(items)
    else:
        df = pd.DataFrame()
    
    df.to_excel(file_path, index=False)
    return str(file_path)
```

**Вывод:** Пустые строки (если они есть в списке) будут сохранены в Excel.

---

## 4. Взаимодействие с Elasticsearch

### 4.1 Формат данных для индексации

Функция `index_document()` (elasticsearch_client.py, строки 39-71):

```python
def index_document(index: str, doc_id: str, body: dict, 
                   client: Optional[Elasticsearch] = None) -> dict:
```

**Параметры:**
- `index`: имя индекса (строка)
- `doc_id`: уникальный идентификатор документа (строка)
- `body`: тело документа (словарь)

**Пример body:**
```python
{
    "name": "Насос циркуляционный Grundfos UPS 25-40",
    "price": 12500.0,
    "supplier": "ООО 'ТеплоСнаб'",
    "description": "Циркуляционный насос для систем отопления"
}
```

### 4.2 Mapping индекса

Функция `create_index()` (строки 74-151) создает индекс со следующей структурой:

```python
body = {
    "mappings": {
        "properties": {
            "name": {
                "type": "text",
                "analyzer": "russian",
                "fields": {"keyword": {"type": "keyword"}}
            },
            "наименование": {
                "type": "text",
                "analyzer": "russian",
                "fields": {"keyword": {"type": "keyword"}}
            },
            "price": {"type": "float"},
            "supplier": {"type": "text", "analyzer": "russian"},
            "description": {"type": "text", "analyzer": "russian"}
        }
    }
}
```

**Ключевые особенности:**
- Поддерживает **оба языка полей**: `name` (англ.) и `наименование` (рус.)
- Использует **русский анализатор** для полнотекстового поиска
- Поле `price` — числовое (float)
- Поля `name` и `наименование` имеют keyword-подполя для точного совпадения

### 4.3 Поиск аналогов

Функция `search_analogs()` (строки 154-230):

```python
def search_analogs(query_name: str, index: str = "equipment", 
                   top_k: int = 5, client: Optional[Elasticsearch] = None) -> list:
```

**Возвращает список словарей:**
```python
[
    {
        "name": "название оборудования",
        "price": 12500.0,
        "supplier": "поставщик",
        # ... любые другие поля из документа
    },
    # ...
]
```

**Логика поиска:**
- Использует `multi_match` запрос по полям `["name", "наименование"]`
- Оператор `"or"` — находит документы, содержащие хотя бы одно из слов запроса
- Возвращает топ-K результатов (по умолчанию 5)
- В результате приоритет отдается полю `name`, если его нет — используется `наименование`

### 4.4 Импорт прайс-листов

Функция `index_price_list()` (строки 233-329):

```python
def index_price_list(file_path: str, index: str = "equipment", 
                     client: Optional[Elasticsearch] = None, 
                     chunk_size: int = 100) -> dict:
```

**Требования к файлу:**
- Поддерживаются форматы: `.xlsx`, `.xls`, `.csv`
- Файл читается через pandas
- **Автоматическая нормализация**: если есть колонка `"наименование"`, но нет `"name"`, создается дублирующая колонка `"name"`

**Возвращает:**
```python
{
    "indexed": int,    # количество успешно проиндексированных документов
    "errors": list     # список ошибок (если есть)
}
```

---

## 5. Парсеры файлов

### 5.1 Поддерживаемые форматы

Функция `parse_any()` (строки 37-101) маршрутизирует файлы по типам:

| Расширение | Парсер | Библиотека |
|------------|--------|------------|
| `.pdf` | `parse_pdf_text()` | pdfplumber |
| `.docx` | `parse_docx()` | python-docx |
| `.doc` | `parse_doc()` | antiword (CLI) |
| `.xlsx`, `.xlsm`, `.xls` | `parse_excel()` | pandas |
| `.dxf` | `parse_dwg_metadata()` | ezdxf |
| `.dwg` | `parse_dwg_metadata()` | ezdxf (требует конвертации) |

### 5.2 Формат вывода парсеров

**Все парсеры возвращают строку (str):**

- **PDF**: текст со всех страниц, разделенный `\n`
- **DOCX**: текст параграфов, разделенный `\n`
- **DOC**: вывод antiword (plain text)
- **Excel**: CSV-строка с разделителем `\t` (табуляция)

**Пример вывода Excel парсера:**
```
Наименование	Количество
Яблоки	10
Груши	5
Апельсины	8
```

---

## 6. Константы и конфигурация

```python
# pipeline.py
MAX_CONTEXT = 32768    # контекстное окно Qwen2.5-14B
RESERVE = 400          # резерв для ответа модели

# LLM endpoint
url = "http://127.0.0.1:1234/v1/chat/completions"
model = "qwen2.5-14b-instruct"
temperature = 0.3

# Elasticsearch
es_url = "http://127.0.0.1:9200"
default_index = "equipment"
```

---

## 7. CLI интерфейс

```bash
python pipeline.py --file <path>          # обработка одного файла
python pipeline.py --dir <path>           # рекурсивная обработка директории
python pipeline.py --gui                  # графический выбор файла (zenity)
python pipeline.py --llm                  # отправить parsed text в LLM
python pipeline.py --llm-multi            # чанкинг + LLM
python pipeline.py --max-tokens <N>       # макс. токенов на чанк (default: 8000)
python pipeline.py --search               # поиск аналогов в Elasticsearch
```

---

## 8. Критические замечания

1. **Нет фильтрации пустых строк** перед сохранением в Excel
2. **Дедупликация не идеальна** — сравнивает только 4 поля, игнорируя ГОСТ, ед_изм, тип
3. **Системный промпт дублируется** в нескольких местах кода (строки 351-362, 486, 779)
4. **Нет валидации JSON от LLM** — если модель вернет невалидный JSON, будет возвращен пустой список
5. **Elasticsearch индекс не создается автоматически** — нужно явно вызывать `create_index()`

---

*Отчет сгенерирован на основе анализа кода проекта по состоянию на 04.07.2026.*
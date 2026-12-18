"""PSD pipeline orchestration (skeleton) for Python 3.14.

Future MVP flow (high level):

1. **Extraction** — route each input file through ``parse_any`` (or individual
   ``parse_*`` functions) and normalize output to a common record shape.
2. **LLM** — chunk and enrich extracted text/tables; optional OCR for scans
   (``parse_pdf_ocr`` or similar).
3. **Classification** — label document sections (estimate vs spec vs drawing).
4. **Elasticsearch** — index normalized chunks for search and deduplication.
5. **Supplier check** — match line items and materials to supplier catalogs or APIs.
6. **Cost** — roll up quantities, units, and prices into project totals.
7. **Streamlit** — lightweight UI for upload, status, and review.

This module only wires stub parser calls; heavy libraries are not imported here.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime
from pathlib import Path

import pandas as pd
import requests
from transformers import AutoTokenizer

from elasticsearch_client import search_analogs

# Constants for dynamic chunking
MAX_CONTEXT = 16384  # context window for the model
RESERVE = 400        # reserve for model response and margin

# Qwen2.5 tokenizer for precise token counting
TOKENIZER = AutoTokenizer.from_pretrained("Qwen/Qwen2.5-14B-Instruct", trust_remote_code=True)


def parse_any(file_path: str) -> str:
    """Route ``file_path`` to the correct parser based on file suffix.

    Uses lazy imports to avoid loading heavy dependencies until needed.

    Args:
        file_path: Path to the file to parse.

    Returns:
        Extracted text content as a string.

    Raises:
        FileNotFoundError: If ``file_path`` does not exist.
        ValueError: If the suffix is unknown or unsupported.

    Supported formats:
        - .pdf — PDF documents (uses pdfplumber)
        - .docx — Word documents (uses python-docx)
        - .doc — Legacy Word documents (uses antiword)
        - .xlsx, .xlsm, .xls — Excel spreadsheets (uses pandas)
        - .dxf — DXF drawings (uses ezdxf; .dwg requires conversion)

    """
    from pathlib import Path

    p = Path(file_path)

    if not p.exists():
        raise FileNotFoundError(f"Input path does not exist: {p}")

    suffix = p.suffix.lower()
    file_path_str = str(p)

    if suffix == ".pdf":
        from parsers.parser_pdf import parse_pdf_text

        return parse_pdf_text(file_path_str)

    if suffix == ".docx":
        from parsers.parser_docx import parse_docx

        return parse_docx(file_path_str)

    if suffix == ".doc":
        from parsers.parser_doc import parse_doc

        return parse_doc(file_path_str)

    if suffix in {".xlsx", ".xlsm", ".xls"}:
        from parsers.parser_excel import parse_excel

        return parse_excel(file_path_str)

    if suffix == ".dxf":
        from parsers.parser_dwg import parse_dwg_metadata

        metadata = parse_dwg_metadata(file_path_str)
        return "\n".join(f"{key}: {value}" for key, value in metadata.items())

    if suffix == ".dwg":
        from parsers.parser_dwg import parse_dwg_metadata

        parse_dwg_metadata(file_path_str)

    raise ValueError(f"Unsupported file type for parse_any: {suffix!r} ({p})")


def extract_step(file_path: str | Path) -> dict:
    """Extraction step: dispatch via ``parse_any`` and wrap result in a dict."""
    content = parse_any(file_path)
    return {
        "content": content,
        "metadata": {
            "path": str(file_path),
            "format": Path(file_path).suffix.lower().lstrip("."),
        },
        "parser": "parse_any",
    }


def llm_enrich_step(parsed: dict) -> dict:
    """Placeholder: send ``parsed['content']`` to an LLM (not wired)."""
    return parsed


def classify_step(enriched: dict) -> dict:
    """Placeholder: classify blocks/sections (not wired)."""
    return enriched


def index_elasticsearch_step(classified: dict) -> dict:
    """Placeholder: push records to Elasticsearch (not wired)."""
    return classified


def supplier_check_step(indexed: dict) -> dict:
    """Placeholder: supplier / catalog validation (not wired)."""
    return indexed


def cost_aggregate_step(checked: dict) -> dict:
    """Placeholder: cost roll-up (not wired)."""
    return checked


def streamlit_present_step(costed: dict) -> dict:
    """Placeholder: Streamlit presentation layer (not wired)."""
    return costed


def run_pipeline(file_path: str | Path) -> dict:
    """Run the skeleton pipeline for a single file.

    Raises:
        FileNotFoundError: If ``file_path`` does not exist (from ``parse_any``).
        ValueError: If the file type is not supported (from ``parse_any``).

    """
    p = Path(file_path)
    data = extract_step(p)
    data = llm_enrich_step(data)
    data = classify_step(data)
    data = index_elasticsearch_step(data)
    data = supplier_check_step(data)
    data = cost_aggregate_step(data)
    return streamlit_present_step(data)


def count_tokens(text: str) -> int:
    """Count tokens in text using Qwen2.5 tokenizer (precise).

    Args:
        text: Input text to count tokens for.

    Returns:
        Exact number of tokens.
    """
    return len(TOKENIZER.encode(text))


def split_text_into_chunks(text: str, system_prompt_tokens: int = 0, overlap_ratio: float = 0.15, max_tokens: int = 8000) -> list[str]:
    """Разбивает текст на чанки с перекрытием, используя точный подсчёт токенов.
    
    Размер чанка ограничен разумным пределом, чтобы модель успевала обработать запрос.
    
    Args:
        text: Текст для разбиения на чанки.
        system_prompt_tokens: Количество токенов в системном промпте (по умолчанию 0).
        overlap_ratio: Доля перекрытия между чанками (по умолчанию 0.15 = 15%).
        max_tokens: Максимальное число токенов в одном чанке (по умолчанию 8000).
    
    Returns:
        Список чанков (строк), каждый из которых не превышает max_chunk_tokens.
    
    Raises:
        ValueError: Если системный промпт слишком длинный или max_chunk_tokens < 500.
    """
    available_tokens = MAX_CONTEXT - system_prompt_tokens - RESERVE
    if available_tokens < 500:
        raise ValueError(f"System prompt is too long. Available tokens per chunk: {available_tokens}, minimum required: 500")
    
    chunk_token_limit = min(available_tokens, max_tokens)
    
    # Разбиваем текст на слова
    words = text.split()
    if not words:
        return []
    
    chunks = []
    current_chunk_words = []
    current_token_count = 0
    
    for word in words:
        # Добавляем слово во временный чанк для проверки
        temp_chunk_words = current_chunk_words + [word]
        temp_chunk = " ".join(temp_chunk_words)
        temp_token_count = count_tokens(temp_chunk)
        
        # Если чанк превышает лимит, сохраняем текущий и начинаем новый
        if temp_token_count > chunk_token_limit and current_chunk_words:
            chunk_text = " ".join(current_chunk_words)
            chunks.append(chunk_text)
            
            # Вычисляем размер перекрытия
            overlap_words_count = max(1, int(len(current_chunk_words) * overlap_ratio))
            overlap_words = current_chunk_words[-overlap_words_count:]
            
            # Начинаем новый чанк с перекрытия
            current_chunk_words = overlap_words
        
        # Добавляем слово в текущий чанк
        current_chunk_words.append(word)
    
    # Добавляем последний чанк
    if current_chunk_words:
        chunks.append(" ".join(current_chunk_words))
    
    return chunks


def save_results_to_excel(items: list, source_file: str, output_dir: str = "test_results") -> str:
    """Сохраняет результаты в Excel файл.
    
    Args:
        items: Список словарей с элементами оборудования/материалов.
        source_file: Путь к исходному файлу (используется для формирования имени).
        output_dir: Папка для сохранения результатов (относительно корня проекта).
    
    Returns:
        Полный путь к сохранённому файлу.
    """
    # Создаём папку output_dir (если её нет) в корне проекта
    output_path = Path(output_dir)
    output_path.mkdir(parents=True, exist_ok=True)
    
    # Формируем имя файла: берём основу имени исходного файла (stem), добавляем текущую дату и время
    source_path = Path(source_file)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    filename = f"{source_path.stem}_{timestamp}.xlsx"
    file_path = output_path / filename
    
    # Преобразуем список словарей items в DataFrame (если список пуст, сохраняем пустой DataFrame)
    if items:
        df = pd.DataFrame(items)
    else:
        df = pd.DataFrame()
    
    # Сохраняем DataFrame в Excel
    df.to_excel(file_path, index=False)
    
    # Возвращаем полный путь к сохранённому файлу
    return str(file_path)


def deduplicate_items(items: list) -> list:
    """Возвращает переданный список без изменений.
    
    По бизнес-требованиям проекта автоматическое схлопывание дубликатов
    из разных контекстов НЕ выполняется. Нам важно полное сохранение
    структуры документа.
    
    Args:
        items: Список словарей с элементами оборудования/материалов.
    
    Returns:
        Тот же список items без изменений.
    """
    return items


def _parse_llm_content(content) -> list:
    """Извлекает список оборудования из ответа LLM с фильтрацией пустых строк."""
    if isinstance(content, list):
        items = content
    elif isinstance(content, dict) and "equipment" in content:
        items = content["equipment"]
    elif isinstance(content, str):
        # Пытаемся найти JSON-массив
        match = re.search(r'\[.*\]', content, re.DOTALL)
        if match:
            try:
                items = json.loads(match.group(0))
            except json.JSONDecodeError:
                items = []
        else:
            items = []
    else:
        items = []
    
    # Фильтрация пустых строк: удаляем элементы с пустым или отсутствующим наименованием
    filtered_items = []
    for item in items:
        if not isinstance(item, dict):
            continue
        
        # Получаем наименование (поддерживаем оба языка)
        name = item.get("наименование", item.get("name", ""))
        
        # Проверяем: None, пустая строка, только пробелы/дефисы
        if name is None or not isinstance(name, str):
            continue
        name_stripped = name.strip()
        if not name_stripped or name_stripped.replace("-", "").strip() == "":
            continue
        
        filtered_items.append(item)
    
    return filtered_items


def _load_system_prompt() -> str:
    """Загружает системный промпт из внешнего файла или возвращает встроенный.
    
    Сначала пытается загрузить промпт из файла system_prompt.txt в корне проекта.
    Если файл не найден или пуст, возвращает встроенный промпт.
    
    Returns:
        Строка с системным промптом.
    """
    # Пытаемся загрузить из внешнего файла
    prompt_file = Path("system_prompt.txt")
    if prompt_file.exists():
        try:
            with open(prompt_file, "r", encoding="utf-8") as f:
                content = f.read().strip()
                if content:
                    return content
        except Exception:
            pass
    
    # Встроенный промпт по умолчанию (резервный вариант)
    default_prompt = (
        "### РОЛЬ\nТы — специалист по анализу проектно-сметной документации (ПСД) и технических заданий (ТЗ) в энергетической отрасли. Твоя задача — извлекать структурированный перечень оборудования и материалов из предоставленного текста.\n\n"
        "### ОСНОВНЫЕ ОПРЕДЕЛЕНИЯ\n1. **Основное оборудование** — крупные, дорогостоящие, функционально значимые единицы, непосредственно участвующие в производственном процессе, подлежащие монтажу и наладке.\n2. **Расходные материалы** — вспомогательные изделия, используемые при монтаже и наладке, не являющиеся частью основного технологического процесса.\n3. Если позиция не подпадает чётко под одну из категорий, относи её к **расходным материалам** (принцип осторожности).\n\n"
        "### ЗАДАЧА\nНайди в тексте все упоминания оборудования и материалов. Для каждой позиции сформируй объект с полями: наименование, марка, гост, характеристики, количество, ед_изм, тип (основное_оборудование или расходный_материал), примечание.\n\n"
        "### КЛАССИФИКАЦИЯ\n**Основное оборудование** – законченные функциональные устройства/агрегаты, непосредственно участвующие в технологическом процессе (генерация, преобразование, коммутация, распределение, управление), требующие монтажа и наладки.\n**Расходные материалы** – изделия, обеспечивающие монтаж, соединение, защиту, но не являющиеся самостоятельными функциональными узлами (кабели, провода, метизы, трубы, лотки, сыпучие материалы, изоляция и т.п.). Если сомневаешься – относи к расходным материалам.\n\n"
        "### ЗАПРЕЩЕНО\n- Включать записи с пустым наименованием.\n- Выдумывать позиции, которых нет в тексте.\n- Создавать отдельные позиции для каждого потребителя, если не перечислены конкретные кабели/провода для них.\n- Объединять разные позиции в одну строку JSON.\n\n"
        "### ВЫВОД\nВерни строго JSON-массив объектов. Если оборудования/материалов не найдено, верни []. Каждая позиция — отдельный объект в массиве. Не добавляй никаких пояснений, только JSON."
    )
    
    return default_prompt


def query_llm(text: str, system_prompt: str = None) -> list:
    """Отправляет текст в LLM и возвращает распарсенный список (или []).
    
    Перед отправкой проверяет, что суммарное количество токенов системного промпта
    и текста не превышает MAX_CONTEXT - RESERVE. При превышении текст обрезается.
    
    Args:
        text: Текст для отправки в LLM.
        system_prompt: Системный промпт. Если не указан, загружается через _load_system_prompt().
    """
    import time
    import requests
    import json as json_module

    url = "http://127.0.0.1:1234/v1/chat/completions"
    
    # Загружаем системный промпт (используем переданный или загружаем по умолчанию)
    if system_prompt is None:
        system_prompt = _load_system_prompt()
    
    # Проверяем лимит токенов и обрезаем text при необходимости
    max_total_tokens = MAX_CONTEXT - RESERVE
    system_tokens = count_tokens(system_prompt)
    text_tokens = count_tokens(text)
    total_tokens = system_tokens + text_tokens
    
    if total_tokens > max_total_tokens:
        # Обрезаем текст, оставляя запас для ответа
        allowed_text_tokens = max_total_tokens - system_tokens
        if allowed_text_tokens <= 0:
            raise ValueError("System prompt is too long to send any user text.")
        
        # Аккуратно обрезаем текст по токенам через TOKENIZER
        encoded_text = TOKENIZER.encode(text)
        truncated_tokens = encoded_text[:allowed_text_tokens]
        text = TOKENIZER.decode(truncated_tokens)
        print(f"Truncated text from {text_tokens} to {allowed_text_tokens} tokens to fit context window.")
        print("WARNING: Text was truncated to fit context window")
    
    # Выводим точное количество токенов
    print(f"Tokens: system={count_tokens(system_prompt)}, text={count_tokens(text)}")
    
    # Очищаем текст от управляющих символов (кроме стандартных whitespace)
    text = re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f]', '', text)
    
    print(f"Chunk size (chars): {len(text)}, tokens: {count_tokens(text)}")

    payload = {
        "model": "qwen2.5-14b-instruct",
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": text}
        ],
        "temperature": 0.3
    }

    max_retries = 3
    retry_delay = 10
    last_exception = None

    for attempt in range(1, max_retries + 1):
        try:
            print("Sending chunk to LLM...")
            resp = requests.post(url, json=payload, timeout=600)
            
            if resp.status_code != 200:
                print(f"Server response (status {resp.status_code}):", resp.text[:500])
                resp.raise_for_status()
            
            # Успех – обрабатываем ответ здесь же
            response_data = resp.json()
            content = response_data["choices"][0]["message"]["content"]
            print("Raw LLM response content:", str(content)[:1000])
            return _parse_llm_content(content)
        except requests.exceptions.ConnectionError as e:
            last_exception = e
            if attempt < max_retries:
                print(f"Retry {attempt}/{max_retries} after connection error...")
                time.sleep(retry_delay)
            else:
                raise RuntimeError(f"Failed to connect after {max_retries} attempts: {e}")
        except requests.exceptions.RequestException as e:
            raise RuntimeError(f"LLM request failed: {e}")

    raise RuntimeError(f"Unexpected error after retries: {last_exception}")


def extract_json_arrays(text: str) -> list:
    """Extract all JSON arrays from text.

    Args:
        text: Text that may contain JSON arrays.

    Returns:
        List of all found JSON arrays (parsed as Python lists).
    """
    results = []
    # Find all JSON array patterns
    # This is a simple approach; for nested structures, a more robust parser may be needed
    depth = 0
    start_idx = None

    for i, char in enumerate(text):
        if char == "[":
            if depth == 0:
                start_idx = i
            depth += 1
        elif char == "]":
            depth -= 1
            if depth == 0 and start_idx is not None:
                try:
                    json_str = text[start_idx : i + 1]
                    parsed = json.loads(json_str)
                    if isinstance(parsed, list):
                        results.append(parsed)
                except json.JSONDecodeError:
                    pass
                start_idx = None

    return results


def process_with_llm_multi(file_path: str, max_tokens: int = 8000) -> list:
    """Process a file by splitting into chunks and querying LLM for each.

    Args:
        file_path: Path to the file to process.
        max_tokens: Maximum tokens per chunk.

    Returns:
        Combined list of all items from all JSON arrays returned by LLM.
    """
    # Extract content from file
    content = parse_any(file_path)

    # Define system prompt (same as in query_llm)
    system_prompt = (
        "### РОЛЬ\nТы — эксперт-аналитик проектно-сметной документации (ПСД) и спецификаций. Твоя задача — извлекать перечни оборудования и материалов из неструктурированного текста и преобразовывать их в структурированный формат JSON.\n\n"
        "### ИНСТРУKЦИЯ ПО ИЗВЛЕЧЕНИЮ\nИзвлеки все элементы оборудования, материалов и комплектующих, встречающиеся в тексте. Для каждого элемента определи его тип:\n- \"основное_оборудование\"\n- \"расходный_материал\"\n\n"
        "### ФОРМАТ ВЫХОДНЫХ DАННЫХ\nТы должен вернуть строго JSON-массив объектов. Не добавляй никаких пояснений или разметки markdown (ЗАПРЕЩЕНО использовать ```json ... ```). Ответ должен начинаться с `[` и заканчиваться на `]`.\n\nКаждый объект должен содержать следующие ключи:\n- \"наименование\"\n- \"марка\"\n- \"гост\"\n- \"характеристики\"\n- \"количество\"\n- \"ед_изм\"\n- \"тип\"\n- \"примечание\""
    )

    # Точно вычисляем system_prompt_tokens через tiktoken
    system_prompt_tokens = count_tokens(system_prompt)

    # Split into chunks
    chunks = split_text_into_chunks(content, system_prompt_tokens=system_prompt_tokens)

    print(f"Split content into {len(chunks)} chunks (system prompt: ~{system_prompt_tokens} tokens):")
    for i, chunk in enumerate(chunks):
        token_count = count_tokens(chunk)
        print(f"  Chunk {i + 1}: {token_count} tokens")

    # Process each chunk with LLM
    all_results: list = []

    for i, chunk in enumerate(chunks):
        print(f"\nProcessing chunk {i + 1}/{len(chunks)}...")
        response = query_llm(chunk)

        # Extract JSON arrays from response content
        # The LLM response contains choices with message content
        if "choices" in response and response["choices"]:
            message_content = response["choices"][0].get("message", {}).get("content", "")
            json_arrays = extract_json_arrays(message_content)
            
            # Combine all arrays
            for arr in json_arrays:
                all_results.extend(arr)

    return all_results


def search_analogs_in_es(equipment_list: list[dict]) -> list[dict]:
    """Search for analogs of equipment in Elasticsearch.

    Args:
        equipment_list: List of dictionaries with a "name" key (equipment name).

    Returns:
        List of dictionaries with analogs found for each equipment item.
        Each result includes the original equipment name and its analogs.
    """
    results: list[dict] = []

    for equipment in equipment_list:
        equipment_name = equipment.get("name", "")
        if not equipment_name:
            continue

        try:
            analogs = search_analogs(equipment_name)
            results.append({
                "original_name": equipment_name,
                "analogs": analogs,
            })
        except Exception as e:
            results.append({
                "original_name": equipment_name,
                "analogs": [],
                "error": str(e),
            })

    return results


def main() -> None:
    """CLI entry: expects a file path argument when extended; for now, documents usage."""
    print("pipeline.py — PSD skeleton. Pass files to run_pipeline() from code or extend CLI.")


# Supported file extensions for directory traversal
SUPPORTED_EXTENSIONS = {".pdf", ".docx", ".doc", ".xlsx", ".xlsm", ".xls", ".dxf", ".dwg"}


def process_directory(dir_path: str) -> None:
    """Recursively process all supported files in a directory.

    Args:
        dir_path: Path to the directory to process.
    """
    from os import walk

    dir_p = Path(dir_path)
    if not dir_p.is_dir():
        print(f"Error: '{dir_path}' is not a directory.")
        return

    found = False
    for root, _, files in walk(dir_path):
        for filename in sorted(files):
            file_path = Path(root) / filename
            if file_path.suffix.lower() in SUPPORTED_EXTENSIONS:
                found = True
                print(f"\n{'=' * 60}")
                print(f"File: {file_path}")
                print('=' * 60)
                try:
                    result = parse_any(str(file_path))
                    print(result)
                except Exception as e:
                    print(f"Error parsing file: {e}")

    if not found:
        print(f"No supported files found in '{dir_path}'.")
        print(f"Supported extensions: {', '.join(sorted(SUPPORTED_EXTENSIONS))}")


def get_file_via_zenity() -> str | None:
    """Open a graphical file selection dialog using zenity.

    Returns:
        The selected file path as a string, or None if the user cancelled.

    Raises:
        RuntimeError: If zenity is not installed.
    """
    import shutil
    import subprocess

    if not shutil.which("zenity"):
        raise RuntimeError(
            "zenity is not installed. Please install it:\n"
            "  - Debian/Ubuntu: sudo apt install zenity\n"
            "  - Fedora: sudo dnf install zenity\n"
            "  - Arch: sudo pacman -S zenity"
        )

    result = subprocess.run(
        ["zenity", "--file-selection", "--title=Выберите документ"],
        capture_output=True,
        text=True,
    )

    if result.returncode != 0:
        # User pressed Cancel or closed the dialog
        return None

    file_path = result.stdout.strip()
    return file_path


if __name__ == "__main__":
    import os
    import sys
    import tempfile

    parser = argparse.ArgumentParser(
        description="PSD pipeline — parse and process documents."
    )
    parser.add_argument(
        "--file",
        type=str,
        help="Path to a single file to parse.",
    )
    parser.add_argument(
        "--dir",
        type=str,
        help="Path to a directory to process recursively.",
    )
    parser.add_argument(
        "--gui",
        action="store_true",
        help="Open a graphical file selection dialog (requires zenity).",
    )
    parser.add_argument(
        "--llm-multi",
        action="store_true",
        help="Process file in chunks using LLM and combine JSON results.",
    )
    parser.add_argument(
        "--max-tokens",
        type=int,
        default=8000,
        help="Maximum tokens per chunk when using --llm-multi (default: 8000).",
    )
    parser.add_argument(
        "--llm",
        action="store_true",
        help="Send parsed text to LM Studio LLM after parsing.",
    )
    parser.add_argument(
        "--search",
        action="store_true",
        help="Search for equipment analogs in Elasticsearch after parsing (and after LLM if --llm is specified).",
    )

    args = parser.parse_args()

    if args.gui:
        try:
            file_path = get_file_via_zenity()
        except RuntimeError as e:
            print(f"Error: {e}")
            sys.exit(1)

        if file_path is None:
            print("Operation cancelled by user.")
            sys.exit(0)

        try:
            result = parse_any(file_path)
            print(result)

            # Если указан флаг --llm, обрабатываем результат через LLM с чанкингом
            if args.llm:
                print("\n" + "=" * 60)
                print("Querying LLM with chunked processing...")
                print("=" * 60)

                # Определяем system_prompt через _load_system_prompt()
                system_prompt = _load_system_prompt()

                # Точно вычисляем system_prompt_tokens через tiktoken
                system_prompt_tokens = count_tokens(system_prompt)

                # Разбиваем результат на чанки через split_text_into_chunks()
                chunks = split_text_into_chunks(result, system_prompt_tokens=system_prompt_tokens)
                print(f"Split content into {len(chunks)} chunks (system prompt: ~{system_prompt_tokens} tokens)")

                llm_responses = []

                # Для каждого чанка вызываем query_llm()
                for i, chunk in enumerate(chunks, 1):
                    print(f"\nProcessing chunk {i}/{len(chunks)}...")
                    try:
                        response = query_llm(chunk)
                        if isinstance(response, list):
                            llm_responses.extend(response)
                            print(f"  ✓ Chunk {i}: extracted {len(response)} items")
                        else:
                            print(f"  ⚠ Chunk {i}: response is not a list, skipping")
                    except Exception as e:
                        print(f"  ⚠ Chunk {i}: Error processing chunk: {e}")
                        continue

                # Дополнительная обработка таблиц для DOCX-файлов
                tables_llm_responses = []
                TABLE_PROMPT = (
                    "Извлеки из этой таблицы перечень оборудования и материалов в JSON-массив. "
                    "Для каждой позиции укажи поля: наименование, марка, гост, характеристики, количество, ед_изм, тип (основное_оборудование или расходный_материал), примечание. "
                    "Основное оборудование — законченные функциональные устройства, требующие монтажа и наладки (трансформаторы, выключатели, щиты, шкафы управления, вентиляторы, нагреватели). "
                    "Расходные материалы — вспомогательные изделия для монтажа, соединения, защиты (кабели, провода, лотки, трубы, крепёж, наконечники, датчики, предохранители, розетки, выключатели, клеммные коробки, изоляционные материалы, штукатурка, краска, пена, дюбели и т.п.). "
                    "Не включай вложенные объекты в поле характеристик — только плоский текст. "
                    "Если таблица не содержит оборудования, верни []."
                )
                try:
                    from parsers.parser_docx import parse_docx_tables
                    tables = parse_docx_tables(file_path)
                    if tables:
                        print(f"\nFound {len(tables)} table(s) in DOCX file. Processing tables...")
                        for table_idx, table in enumerate(tables, 1):
                            # Преобразуем таблицу в строку с разделителями-табуляциями
                            table_str = '\n'.join('\t'.join(cell for cell in row) for row in table)
                            if table_str.strip():
                                print(f"  Processing table {table_idx}/{len(tables)}...")
                                try:
                                    table_response = query_llm(table_str, system_prompt=TABLE_PROMPT)
                                    if isinstance(table_response, list):
                                        tables_llm_responses.extend(table_response)
                                        print(f"    ✓ Table {table_idx}: extracted {len(table_response)} items")
                                    else:
                                        print(f"    ⚠ Table {table_idx}: response is not a list, skipping")
                                except Exception as e:
                                    print(f"    ⚠ Table {table_idx}: Error processing table: {e}")
                except ImportError:
                    pass  # Функция parse_docx_tables недоступна
                except FileNotFoundError:
                    pass  # Файл не найден (маловероятно, так как уже проверен)
                except ValueError:
                    pass  # Файл не является валидным .docx файлом

                # Добавляем результаты из таблиц к общим ответам
                if tables_llm_responses:
                    llm_responses.extend(tables_llm_responses)
                    print(f"\nTotal items after table processing: {len(llm_responses)}")

                # Собрать ответы, выполнить дедупликацию, сохранить результат в Excel
                if llm_responses:
                    # Flatten the list if it contains nested lists
                    flat_results = []
                    for resp in llm_responses:
                        if isinstance(resp, list):
                            flat_results.extend(resp)
                        else:
                            flat_results.append(resp)

                    # Применяем дедупликацию
                    deduplicated_results = deduplicate_items(flat_results)

                    print("\n" + "=" * 60)
                    print("Combined LLM results (after deduplication):")
                    print("=" * 60)
                    print(json.dumps(deduplicated_results, indent=2, ensure_ascii=False))
                    print(f"\nDeduplication: {len(flat_results)} -> {len(deduplicated_results)} items")

                    # Сохраняем результаты в Excel через save_results_to_excel()
                    saved_file = save_results_to_excel(deduplicated_results, file_path)
                    print(f"Results saved to {saved_file}")
                else:
                    print("\nNo valid JSON responses received from LLM.")
        except FileNotFoundError as e:
            print(f"Error: {e}")
            sys.exit(1)
        except ValueError as e:
            print(f"Error: {e}")
            sys.exit(1)
    elif args.file:
        # Process single file
        if args.llm_multi:
            # Process with LLM multi-chunk mode
            try:
                result = process_with_llm_multi(args.file, args.max_tokens)
                print("\n" + "=" * 60)
                print("Combined LLM results:")
                print("=" * 60)
                print(json.dumps(result, indent=2, ensure_ascii=False))
            except FileNotFoundError as e:
                print(f"Error: {e}")
                sys.exit(1)
            except ValueError as e:
                print(f"Error: {e}")
                sys.exit(1)
        else:
            try:
                result = parse_any(args.file)
                print(result)
                llm_responses = []
                if args.llm:
                    print("\n" + "=" * 60)
                    print("Querying LLM with chunked processing...")
                    print("=" * 60)
                    
                    # Define system prompt (same as in query_llm)
                    system_prompt = "### РОЛЬ\nТы — специалист по анализу проектно-сметной документации (ПСД) и технических заданий (ТЗ) в энергетической отрасли. Твоя задача — извлекать структурированный перечень оборудования и материалов из предоставленного текста.\n\n### ОСНОВНЫЕ ОПРЕДЕЛЕНИЯ\n1. **Основное оборудование** — крупные, дорогостоящие, функционально значимые единицы, непосредственно участвующие в производственном процессе, подлежащие монтажу и наладке. Примеры: трансформаторы (силовые, измерительные), выключатели (элегазовые, вакуумные), разъединители, комплектные распределительные устройства (КРУ, КРУЭ), реакторы, генераторы, электродвигатели мощностью свыше 100 кВт, щиты управления, панели релейной защиты.\n2. **Расходные материалы** — вспомогательные изделия, используемые при монтаже и наладке, но не являющиеся частью основного технологического процесса. Примеры: кабельная продукция (силовые и контрольные кабели, кроме уникальных маслонаполненных свыше 110 кВ), провода, метизы (болты, гайки, шайбы), опорные конструкции, лотки, кабель-каналы, изоляционные материалы, наконечники, гильзы, бирки маркировочные, масла, смазки, растворители.\n3. Если позиция не подпадает чётко под одну из двух категорий, относи её к **расходным материалам** (принцип осторожности).\n\n### ВХОДНЫЕ ДАННЫЕ\nТебе будет передан текст, извлечённый из проектного документа (спецификации, ведомости, технического задания). Текст может содержать таблицы, представленные в виде строк с разделителями (табуляция, пробелы), а также обычные абзацы.\n\n### ЗАДАЧА (строго по шагам)\n\n#### Шаг 1. Извлечение позиций\nИзвлеки из текста все позиции, которые относятся к оборудованию или материалам. Для каждой позиции определи следующие атрибуты (если информация присутствует):\n- **Наименование** — полное название оборудования/материала.\n- **Марка/Модель** — заводская марка, тип, модель (например, \"ТМ-400/10\", \"ВБЭ-10-20/630\").\n- **ГОСТ/ТУ** — ссылка на нормативный документ (ГОСТ, ТУ) при наличии.\n- **Технические характеристики** — ключевые параметры (мощность, напряжение, ток, габариты, климатическое исполнение, масса и т.п.).\n- **Количество** — число единиц (штуки, метры, килограммы и т.п.).\n- **Единица измерения** — шт., м., кг., компл. и т.д.\n- **Примечания** — любая дополнительная информация (производитель, требования к упаковке, особым условиям поставки).\n\nЕсли какой-либо атрибут не указан в тексте явно, оставь поле пустым. **Никогда не додумывай характеристики, не добавляй информацию от себя!**\n\n#### Шаг 2. Классификация\nКаждую извлечённую позицию отнеси к одной из двух категорий:\n- **Основное оборудование**\n- **Расходные материалы**\n\nПри классификации руководствуйся определениями из раздела «ОСНОВНЫЕ ОПРЕДЕЛЕНИЯ» и приведёнными ниже примерами.\n\n#### Шаг 3. Формирование вывода\nСформируй ответ строго в формате JSON-массива, где каждый элемент — объект с полями:\n```json\n{\n  \"наименование\": \"...\",\n  \"марка\": \"...\",\n  \"гост\": \"...\",\n  \"характеристики\": \"...\",\n  \"количество\": \"...\",\n  \"ед_изм\": \"...\",\n  \"тип\": \"основное_оборудование\" | \"расходный_материал\",\n  \"примечание\": \"...\"\n}\n```\n\n### ПРИМЕРЫ\n\n**Входной текст:**\nТрансформатор силовой масляный ТМ-400/10-0,4 кВ, ГОСТ 11677-85, 400 кВА, 10/0,4 кВ, климатическое исполнение У3, масса 1900 кг, количество 2 шт.\nКабель силовой ВВГнг-LS 4х2,5 мм2, ТУ 16.K01-37-2003, 500 м.\nВыключатель вакуумный ВБЭ-10-20/630 У3, ГОСТ 687-78, 10 кВ, 20 кА, количество 1 шт.\nЛоток кабельный ЛМ-400х80, количество 30 м.\n\n**Выходной JSON:**\n[\n  {\n    \"наименование\": \"Трансформатор силовой масляный\",\n    \"марка\": \"ТМ-400/10-0,4\",\n    \"гост\": \"ГОСТ 11677-85\",\n    \"характеристики\": \"400 кВА, 10/0,4 кВ, климатическое исполнение У3, масса 1900 кг\",\n    \"количество\": \"2\",\n    \"ед_изм\": \"шт.\",\n    \"тип\": \"основное_оборудование\",\n    \"примечание\": \"\"\n  },\n  {\n    \"наименование\": \"Кабель силовой ВВГнг-LS 4х2,5 мм2\",\n    \"марка\": \"ВВГнг-LS 4х2,5\",\n    \"гост\": \"ТУ 16.K01-37-2003\",\n    \"характеристики\": \"4х2,5 мм2\",\n    \"количество\": \"500\",\n    \"ед_изм\": \"м\",\n    \"тип\": \"расходный_материал\",\n    \"примечание\": \"\"\n  },\n  {\n    \"наименование\": \"Выключатель вакуумный\",\n    \"марка\": \"ВБЭ-10-20/630\",\n    \"гост\": \"ГОСТ 687-78\",\n    \"характеристики\": \"10 кВ, 20 кА, климатическое исполнение У3\",\n    \"количество\": \"1\",\n    \"ед_изм\": \"шт.\",\n    \"тип\": \"основное_оборудование\",\n    \"примечание\": \"\"\n  },\n  {\n    \"наименование\": \"Лоток кабельный ЛМ-400х80\",\n    \"марка\": \"ЛМ-400х80\",\n    \"гост\": \"\",\n    \"характеристики\": \"400х80 мм\",\n    \"количество\": \"30\",\n    \"ед_изм\": \"м\",\n    \"тип\": \"расходный_материал\",\n    \"примечание\": \"\"\n  }\n]\n\n### ВАЖНЫЕ ПРАВИЛА И ОГРАНИЧЕНИЯ\n1. Строго следуй шагам: сначала извлеки все позиции, потом классифицируй.\n2. Не пропускай позиции: если в тексте упоминается оборудование или материал, оно должно попасть в JSON, даже если для него мало атрибутов.\n3. Не выдумывай данные: если марка или ГОСТ не указаны, оставь поле пустым.\n4. Единицы измерения: если в тексте не указаны явно, попробуй определить из контекста (для кабелей — м, для оборудования — шт. и т.п.). Если определить невозможно, напиши \"не указано\".\n5. Не добавляй лишнего: не включай в JSON текст, не относящийся к оборудованию/материалам (например, заголовки разделов, общие фразы, реквизиты документа).\n6. Категория «основное_оборудование»: только то, что прямо соответствует определению. Всё сомнительное относи к «расходный_материал».\n7. Обработка ошибок: если в тексте встретится явно ошибочная или противоречивая информация (например, количество \"0\"), всё равно добавь позицию, но в примечании укажи \"проверить\".\n8. Формат JSON: обязательно используй двойные кавычки, без trailing commas. Проверь, что JSON валиден.\n9. Язык ответа: весь JSON должен быть на русском языке (наименования полей кириллицей), кроме случаев, когда в исходном тексте были латинские обозначения (их оставляй как есть).\n10. Работа с таблицами: если текст содержит строки, похожие на таблицу (данные разделены табуляцией или повторяющимися пробелами), попытайся разобрать их, соблюдая соответствие столбцов.\n\n### ПОДСКАЗКИ ПО ТИПОВЫМ СИТУАЦИЯМ\n- Если перечислено несколько одинаковых единиц с разными длинами (например, \"лоток ЛМ-400х80: 10 м, лоток ЛМ-400х100: 20 м\"), создавай для каждой марки отдельную запись.\n- Для кабельной продукции в характеристиках обязательно указывай сечение и количество жил.\n- Для трансформаторов и выключателей в характеристиках обязательно указывай номинальное напряжение (кВ) и мощность (кВА/кВт) или ток отключения (кА).\n- Климатическое исполнение (У3, УХЛ1 и т.п.) включай в характеристики, если оно указано.\n\n### ЗАВЕРШЕНИЕ\nПолучив от пользователя текст, действуй строго по описанной процедуре. Готовый JSON-массив верни без каких-либо дополнительных сообщений."
                    
                    # Точно вычисляем system_prompt_tokens через tiktoken
                    system_prompt_tokens = count_tokens(system_prompt)
                    
                    # Split parsed text into chunks, accounting for system prompt
                    chunks = split_text_into_chunks(result, system_prompt_tokens=system_prompt_tokens)
                    print(f"Split content into {len(chunks)} chunks (system prompt: ~{system_prompt_tokens} tokens)")
                    
                    # Process each chunk
                    for i, chunk in enumerate(chunks, 1):
                        print(f"\nProcessing chunk {i}/{len(chunks)}...")
                        try:
                            response = query_llm(chunk)
                            if isinstance(response, list):
                                llm_responses.extend(response)
                                print(f"  ✓ Chunk {i}: extracted {len(response)} items")
                            else:
                                print(f"  ⚠ Chunk {i}: response is not a list, skipping")
                        except Exception as e:
                            print(f"  ⚠ Chunk {i}: Error processing chunk: {e}")
                            continue

                    # Дополнительная обработка таблиц для DOCX-файлов
                    tables_llm_responses = []
                    TABLE_PROMPT = (
                        "Извлеки из этой таблицы перечень оборудования и материалов в JSON-массив. "
                        "Для каждой позиции укажи поля: наименование, марка, гост, характеристики, количество, ед_изм, тип (основное_оборудование или расходный_материал), примечание. "
                        "Основное оборудование — законченные функциональные устройства, требующие монтажа и наладки (трансформаторы, выключатели, щиты, шкафы управления, вентиляторы, нагреватели). "
                        "Расходные материалы — вспомогательные изделия для монтажа, соединения, защиты (кабели, провода, лотки, трубы, крепёж, наконечники, датчики, предохранители, розетки, выключатели, клеммные коробки, изоляционные материалы, штукатурка, краска, пена, дюбели и т.п.). "
                        "Не включай вложенные объекты в поле характеристик — только плоский текст. "
                        "Если таблица не содержит оборудования, верни []."
                    )
                    try:
                        from parsers.parser_docx import parse_docx_tables
                        tables = parse_docx_tables(args.file)
                        if tables:
                            print(f"\nFound {len(tables)} table(s) in DOCX file. Processing tables...")
                            for table_idx, table in enumerate(tables, 1):
                                # Преобразуем таблицу в строку с разделителями-табуляциями
                                table_str = '\n'.join('\t'.join(cell for cell in row) for row in table)
                                if table_str.strip():
                                    print(f"  Processing table {table_idx}/{len(tables)}...")
                                    try:
                                        table_response = query_llm(table_str, system_prompt=TABLE_PROMPT)
                                        if isinstance(table_response, list):
                                            tables_llm_responses.extend(table_response)
                                            print(f"    ✓ Table {table_idx}: extracted {len(table_response)} items")
                                        else:
                                            print(f"    ⚠ Table {table_idx}: response is not a list, skipping")
                                    except Exception as e:
                                        print(f"    ⚠ Table {table_idx}: Error processing table: {e}")
                    except ImportError:
                        pass  # Функция parse_docx_tables недоступна
                    except FileNotFoundError:
                        pass  # Файл не найден
                    except ValueError:
                        pass  # Файл не является валидным .docx файлом

                    # Добавляем результаты из таблиц к общим ответам
                    if tables_llm_responses:
                        llm_responses.extend(tables_llm_responses)
                        print(f"\nTotal items after table processing: {len(llm_responses)}")

                    # Применяем дедупликацию к итоговым результатам
                    if llm_responses:
                        # Flatten the list if it contains nested lists
                        flat_results = []
                        for resp in llm_responses:
                            if isinstance(resp, list):
                                flat_results.extend(resp)
                            else:
                                flat_results.append(resp)
                        
                        # Применяем дедупликацию
                        deduplicated_results = deduplicate_items(flat_results)

                        # Фильтрация записей с пустым наименованием
                        filtered_results = []
                        for item in deduplicated_results:
                            if isinstance(item, dict):
                                name = item.get("наименование", item.get("name", ""))
                                if name is not None and isinstance(name, str) and name.strip():
                                    filtered_results.append(item)
                        filtered_count = len(deduplicated_results) - len(filtered_results)
                        if filtered_count > 0:
                            print(f"Filtered out {filtered_count} empty-name items.")
                        deduplicated_results = filtered_results

                        print("\n" + "=" * 60)
                        print("Combined LLM results (after deduplication):")
                        print("=" * 60)
                        print(json.dumps(deduplicated_results, indent=2, ensure_ascii=False))
                        print(f"\nDeduplication: {len(flat_results)} -> {len(deduplicated_results)} items")
                        
                        # Сохраняем результаты в Excel
                        saved_file = save_results_to_excel(deduplicated_results, args.file)
                        print(f"Results saved to {saved_file}")
                    else:
                        print("\nNo valid JSON responses received from LLM.")
                if args.search:
                    print("\n" + "=" * 60)
                    print("Searching for equipment analogs in Elasticsearch...")
                    print("=" * 60)
                    equipment_list: list[dict] = []
                    # Extract equipment from all valid LLM responses
                    for llm_data in llm_responses:
                        # If the response is a list, iterate through items
                        if isinstance(llm_data, list):
                            for item in llm_data:
                                if isinstance(item, dict) and "name" in item:
                                    equipment_list.append(item)
                        # If the response is a dict, check if it has a "name" key
                        elif isinstance(llm_data, dict) and "name" in llm_data:
                            equipment_list.append(llm_data)
                    if not equipment_list:
                        print("No equipment list found in LLM responses or LLM not used. Search skipped.")
                    else:
                        search_results = search_analogs_in_es(equipment_list)
                        print(json.dumps(search_results, indent=2, ensure_ascii=False))
            except FileNotFoundError as e:
                print(f"Error: {e}")
                sys.exit(1)
            except ValueError as e:
                print(f"Error: {e}")
                sys.exit(1)
            except RuntimeError as e:
                print(f"LLM Error: {e}")
                sys.exit(1)
    elif args.dir:
        # Process directory recursively
        process_directory(args.dir)
    else:
        # Test PDF parsing with DejaVu font for Cyrillic support
        print("=" * 60)
        print("Testing PDF parsing...")
        print("=" * 60)

        pdf_temp_path = None
        try:
            from fpdf import FPDF

            pdf_temp_path = tempfile.NamedTemporaryFile(suffix=".pdf", delete=False).name

            pdf = FPDF()
            pdf.add_page()
            # Try to use DejaVu font for Cyrillic support
            try:
                pdf.add_font("DejaVu", "", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", uni=True)
                pdf.set_font("DejaVu", size=12)
            except Exception:
                pdf.set_font("Helvetica", size=12)
            pdf.cell(200, 10, txt="Трансформатор", ln=True, align="C")
            pdf.cell(200, 10, txt="Кабель", ln=True, align="C")
            pdf.output(pdf_temp_path)

            result = parse_any(pdf_temp_path)
            print(f"PDF result:\n{result}\n")

        except ImportError as e:
            print(f"PDF test skipped: {e}")
        finally:
            if pdf_temp_path and os.path.exists(pdf_temp_path):
                os.unlink(pdf_temp_path)
                print(f"Temporary PDF file '{pdf_temp_path}' deleted.")

        # Test Excel parsing
        print("\n" + "=" * 60)
        print("Testing Excel parsing...")
        print("=" * 60)

        excel_temp_path = None
        try:
            import pandas as pd

            df = pd.DataFrame({
                "Наименование": ["Яблоки", "Груши", "Апельсины"],
                "Количество": [10, 5, 8]
            })

            excel_temp_path = tempfile.NamedTemporaryFile(suffix=".xlsx", delete=False).name

            df.to_excel(excel_temp_path, index=False, engine="openpyxl")

            result = parse_any(excel_temp_path)
            print(f"Excel result:\n{result}\n")

        except ImportError as e:
            print(f"Excel test skipped: {e}")
        finally:
            if excel_temp_path and os.path.exists(excel_temp_path):
                os.unlink(excel_temp_path)
                print(f"Temporary Excel file '{excel_temp_path}' deleted.")

        # Test unsupported file type
        print("\n" + "=" * 60)
        print("Testing unsupported file type...")
        print("=" * 60)

        try:
            parse_any("test.xyz")
        except ValueError as e:
            print(f"Expected error: {e}")
        except FileNotFoundError as e:
            print(f"Expected error: {e}")

        print("\nAll tests completed!")

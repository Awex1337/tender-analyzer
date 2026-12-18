import docx
import os
import tempfile


def parse_docx(file_path: str) -> str:
    """
    Извлекает весь текст из параграфов .docx файла.

    Args:
        file_path: Путь к .docx файлу.

    Returns:
        Текст файла, параграфы разделены символом новой строки.

    Raises:
        FileNotFoundError: Если файл не найден.
        ValueError: Если файл не является валидным .docx файлом.
    """
    if not os.path.exists(file_path):
        raise FileNotFoundError(f"Файл не найден: {file_path}")

    try:
        document = docx.Document(file_path)
    except Exception as e:
        raise ValueError(f"Не удалось открыть .docx файл: {e}")

    paragraphs = [paragraph.text for paragraph in document.paragraphs]
    return '\n'.join(paragraphs)


def parse_docx_tables(file_path: str) -> list[list[list[str]]]:
    """
    Извлекает все таблицы из .docx файла.

    Args:
        file_path: Путь к .docx файлу.

    Returns:
        Список таблиц, где каждая таблица — это список строк,
        а строка — список значений ячеек (текст).

    Raises:
        FileNotFoundError: Если файл не найден.
        ValueError: Если файл не является валидным .docx файлом.
    """
    if not os.path.exists(file_path):
        raise FileNotFoundError(f"Файл не найден: {file_path}")

    try:
        document = docx.Document(file_path)
    except Exception as e:
        raise ValueError(f"Не удалось открыть .docx файл: {e}")

    tables = []
    for table in document.tables:
        table_data = []
        for row in table.rows:
            row_data = [cell.text for cell in row.cells]
            table_data.append(row_data)
        tables.append(table_data)

    return tables


if __name__ == "__main__":
    # Создаём временный .docx файл с несколькими параграфами
    temp_file = tempfile.NamedTemporaryFile(suffix='.docx', delete=False)
    temp_path = temp_file.name
    temp_file.close()

    doc = docx.Document()
    doc.add_paragraph("Первый параграф текста.")
    doc.add_paragraph("Второй параграф с другим содержанием.")
    doc.add_paragraph("Третий параграф для завершения.")
    doc.save(temp_path)

    try:
        result = parse_docx(temp_path)
        print(result)
    finally:
        os.unlink(temp_path)
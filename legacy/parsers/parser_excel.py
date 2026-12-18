import pandas as pd
import os
import tempfile


def parse_excel(file_path: str, sheet_name: str | int = 0) -> str:
    """
    Читает Excel-файл и возвращает CSV-строку с разделителем '\\t'.

    Args:
        file_path: Путь к Excel-файлу.
        sheet_name: Имя или индекс листа (по умолчанию 0).

    Returns:
        CSV-строка с разделителем '\\t'.

    Raises:
        FileNotFoundError: Если файл не найден.
        ValueError: Если лист не найден.
    """
    if not os.path.exists(file_path):
        raise FileNotFoundError(f"Файл не найден: {file_path}")

    try:
        excel_file = pd.ExcelFile(file_path)
    except Exception as e:
        raise ValueError(f"Не удалось прочитать файл: {e}")

    if isinstance(sheet_name, str):
        if sheet_name not in excel_file.sheet_names:
            raise ValueError(f"Лист '{sheet_name}' не найден. Доступные листы: {excel_file.sheet_names}")
    elif isinstance(sheet_name, int):
        if sheet_name < 0 or sheet_name >= len(excel_file.sheet_names):
            raise ValueError(f"Индекс листа {sheet_name} вне диапазона. Доступно листов: {len(excel_file.sheet_names)}")
    else:
        raise ValueError(f"Неверный тип sheet_name: {type(sheet_name)}")

    df = pd.read_excel(excel_file, sheet_name=sheet_name)
    return df.to_csv(sep='\t', index=False)


if __name__ == "__main__":
    # Создаём тестовый DataFrame
    df = pd.DataFrame({
        "Наименование": ["Яблоки", "Груши", "Апельсины"],
        "Количество": [10, 5, 8]
    })

    # Сохраняем во временный .xlsx файл
    temp_file = tempfile.NamedTemporaryFile(suffix=".xlsx", delete=False)
    temp_path = temp_file.name
    temp_file.close()

    df.to_excel(temp_path, index=False, engine="openpyxl")

    try:
        # Вызываем parse_excel и печатаем результат
        result = parse_excel(temp_path)
        print(result)
    finally:
        # Удаляем временный файл
        if os.path.exists(temp_path):
            os.remove(temp_path)
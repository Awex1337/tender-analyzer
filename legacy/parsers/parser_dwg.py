import os
import tempfile

import ezdxf


def parse_dwg_metadata(file_path: str) -> dict:
    """
    Извлекает метаданные из файлов DWG/DXF.

    Для файлов .dxf используется библиотека ezdxf.
    Для файлов .dwg выбрасывается NotImplementedError с предложением конвертировать в DXF.

    Args:
        file_path: Путь к файлу .dwg или .dxf.

    Returns:
        Словарь с полями: title, author, date.

    Raises:
        FileNotFoundError: Если файл не найден.
        NotImplementedError: Для файлов .dwg (требуется конвертация в DXF).
    """
    if not os.path.exists(file_path):
        raise FileNotFoundError(f"Файл не найден: {file_path}")

    _, ext = os.path.splitext(file_path)
    ext = ext.lower()

    if ext == ".dwg":
        raise NotImplementedError(
            "Обработка файлов .dwg не поддерживается. Пожалуйста, конвертируйте файл в формат DXF."
        )

    if ext == ".dxf":
        doc = ezdxf.readfile(file_path)
        header = doc.header
        metadata = {
            "title": header.get("$DWGCODEPAGE", default=""),
            "author": header.get("$LASTSAVEDBY", default=""),
            "date": header.get("$TDCREATE", default=""),
        }
        return metadata

    raise ValueError(f"Неподдерживаемый формат файла: {ext}")


if __name__ == "__main__":
    # Создаём простую DXF-схему для тестирования
    doc = ezdxf.new()
    doc.header["$DWGCODEPAGE"] = "ANSI_1252"
    doc.header["$LASTSAVEDBY"] = "TestAuthor"
    # $TDCREATE хранится как юлианская дата (число с плавающей точкой)
    doc.header["$TDCREATE"] = 2459200.5

    with tempfile.NamedTemporaryFile(suffix=".dxf", delete=False) as tmp:
        tmp_path = tmp.name

    try:
        doc.saveas(tmp_path)
        result = parse_dwg_metadata(tmp_path)
        print(result)
    finally:
        os.unlink(tmp_path)
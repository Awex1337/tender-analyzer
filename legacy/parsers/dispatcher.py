"""Dispatch input files to format-specific parser stubs by suffix.

This module provides the ``parse_any`` function that routes files to
the appropriate parser based on file extension, using lazy imports
to avoid loading heavy dependencies until needed.
"""

from __future__ import annotations

import os
from pathlib import Path


def parse_any(file_path: str | Path) -> str:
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
    # Normalize path
    p = Path(file_path)

    # Check file existence first
    if not p.exists():
        raise FileNotFoundError(f"Input path does not exist: {p}")

    # Determine file type by extension
    suffix = p.suffix.lower()
    file_path_str = str(p)

    # Dispatch with lazy imports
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
        # Convert metadata dict to string representation
        return "\n".join(f"{key}: {value}" for key, value in metadata.items())

    if suffix == ".dwg":
        from parsers.parser_dwg import parse_dwg_metadata

        # This will raise NotImplementedError with instructions
        parse_dwg_metadata(file_path_str)

    raise ValueError(f"Unsupported file type for parse_any: {suffix!r} ({p})")


if __name__ == "__main__":
    import tempfile

    # Test PDF parsing
    print("=" * 60)
    print("Testing PDF parsing...")
    print("=" * 60)

    pdf_temp_path = None
    try:
        from fpdf import FPDF

        pdf_temp_path = tempfile.NamedTemporaryFile(
            suffix=".pdf", delete=False
        ).name

        pdf = FPDF()
        pdf.add_page()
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

        excel_temp_path = tempfile.NamedTemporaryFile(
            suffix=".xlsx", delete=False
        ).name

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
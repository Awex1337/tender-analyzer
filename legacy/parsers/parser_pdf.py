"""PDF parser module for text extraction from PDF files.

This module provides functionality to extract text content from PDF files
using pdfplumber library.
"""

from __future__ import annotations

import os
import tempfile

import pdfplumber
from fpdf import FPDF


def parse_pdf_text(file_path: str) -> str:
    """Extract text content from a PDF file.

    Opens the PDF file using pdfplumber and extracts text from all pages,
    joining them with newline characters.

    Args:
        file_path: Path to the PDF file to parse.

    Returns:
        Extracted text content from all pages of the PDF.

    Raises:
        FileNotFoundError: If the specified file does not exist.
        ValueError: If the file is not a PDF (doesn't have .pdf extension).

    Example:
        >>> text = parse_pdf_text("document.pdf")
        >>> print(text)
    """
    if not os.path.exists(file_path):
        raise FileNotFoundError(f"File not found: {file_path}")

    if not file_path.lower().endswith(".pdf"):
        raise ValueError(f"File is not a PDF: {file_path}")

    pages_text = []
    with pdfplumber.open(file_path) as pdf:
        for page in pdf.pages:
            text = page.extract_text()
            if text:
                pages_text.append(text)

    return "\n".join(pages_text)


class UnicodePDF(FPDF):
    """Custom PDF class with Unicode support using DejaVu font."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.add_font("DejaVu", "", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", uni=True)

    def set_unicode_font(self, size=12):
        self.set_font("DejaVu", size=size)


if __name__ == "__main__":
    temp_path = None
    try:
        temp_path = tempfile.NamedTemporaryFile(
            suffix=".pdf", delete=False
        ).name

        pdf = UnicodePDF()
        pdf.add_page()
        pdf.set_unicode_font(size=12)
        pdf.cell(200, 10, txt="Трансформатор", ln=True, align="C")
        pdf.cell(200, 10, txt="Кабель", ln=True, align="C")
        pdf.output(temp_path)

        result = parse_pdf_text(temp_path)
        print("Extracted text:")
        print(result)

        assert "Трансформатор" in result, "Keyword 'Трансформатор' not found"
        assert "Кабель" in result, "Keyword 'Кабель' not found"
        print("\nAll keywords found successfully!")

    finally:
        if temp_path and os.path.exists(temp_path):
            os.unlink(temp_path)
            print(f"Temporary file '{temp_path}' deleted.")
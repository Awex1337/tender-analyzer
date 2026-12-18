"""
PDF OCR parser module.
Converts PDF pages to images and extracts text using EasyOCR.
"""

import os
import tempfile

import numpy as np
from fpdf import FPDF


class UnicodePDF(FPDF):
    """Custom PDF class with Unicode support using DejaVu font."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.add_font("DejaVu", "", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", uni=True)

    def set_unicode_font(self, size=12):
        self.set_font("DejaVu", size=size)


def parse_pdf_scans(file_path: str, language: list = ['ru']) -> str:
    """
    Convert PDF to images and extract text using EasyOCR.

    Args:
        file_path: Path to the PDF file.
        language: List of languages for OCR (default: ['ru']).

    Returns:
        Extracted text from all pages combined.

    Raises:
        FileNotFoundError: If the PDF file does not exist.
        RuntimeError: If pdf2image is not installed.
    """
    if not os.path.exists(file_path):
        raise FileNotFoundError(f"PDF file not found: {file_path}")

    try:
        from pdf2image import convert_from_path
    except ImportError:
        raise RuntimeError(
            "pdf2image is not installed. "
            "Install it with: pip install pdf2image. "
            "Also ensure poppler is installed on your system: "
            "https://pdf2image.readthedocs.io/en/latest/installation.html"
        )

    try:
        import easyocr
    except ImportError:
        raise RuntimeError(
            "EasyOCR is not installed. "
            "Install it with: pip install easyocr"
        )

    # Convert PDF pages to images
    images = convert_from_path(file_path)

    # Initialize EasyOCR reader
    reader = easyocr.Reader(language, gpu=True)

    # Extract text from each page
    all_text = []
    for image in images:
        # Convert PIL image to numpy array for EasyOCR compatibility
        image_array = np.array(image)
        result = reader.readtext(image_array)
        page_text = " ".join([text for (_, text, _) in result])
        all_text.append(page_text)

    return "\n".join(all_text)


if __name__ == "__main__":
    # Create a temporary PDF with text using UnicodePDF for Cyrillic support
    pdf = UnicodePDF()
    pdf.add_page()
    pdf.set_unicode_font(size=12)
    pdf.cell(200, 10, txt="Привет мир! Это тестовый PDF для OCR.", ln=True, align="C")
    pdf.cell(200, 10, txt="Hello World! This is a test PDF for OCR.", ln=True, align="C")

    temp_pdf = tempfile.NamedTemporaryFile(suffix=".pdf", delete=False)
    temp_pdf_path = temp_pdf.name
    temp_pdf.close()

    pdf.output(temp_pdf_path)

    try:
        result = parse_pdf_scans(temp_pdf_path, language=['ru', 'en'])
        print("Extracted text:")
        print(result)
    finally:
        os.unlink(temp_pdf_path)
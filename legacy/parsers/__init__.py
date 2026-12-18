"""Format-specific parsers and ``parse_any`` dispatcher for PSD document processing.

All format-specific parsers are imported lazily via ``parse_any`` to avoid
loading heavy dependencies (pdfplumber, pandas, python-docx, etc.) until needed.
"""

from __future__ import annotations

from parsers.dispatcher import parse_any

__all__ = ["parse_any"]
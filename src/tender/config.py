"""Configuration helpers for the tender analyzer.

The module exposes pure functions only: no global state, no caching and no
filesystem side effects (nothing is created on disk).
"""

from __future__ import annotations

import os
from pathlib import Path

#: Environment variable that overrides the default data directory location.
DATA_DIR_ENV_VAR = "TENDER_DATA_DIR"

#: Data directory used when ``TENDER_DATA_DIR`` is unset or empty.
DEFAULT_DATA_DIR = "~/tender-data"


def data_dir() -> Path:
    """Return the root directory with tender data.

    The location is read from the ``TENDER_DATA_DIR`` environment variable on
    every call. If the variable is missing, empty or contains only whitespace,
    ``~/tender-data`` is used instead. The returned path is expanded via
    :meth:`pathlib.Path.expanduser` but is never created.

    Returns:
        Path to the data directory (may not exist yet).
    """
    configured = os.environ.get(DATA_DIR_ENV_VAR)
    if not configured or not configured.strip():
        return Path(DEFAULT_DATA_DIR).expanduser()
    return Path(configured).expanduser()


def gold_dir() -> Path:
    """Return the directory with golden reference sheets.

    Returns:
        ``data_dir() / "gold"``.
    """
    return data_dir() / "gold"

"""Normalization helpers for tender position names and measurement units."""

from __future__ import annotations

import re

__all__ = ["norm_text", "numeric_tokens", "norm_unit", "exact_unit", "split_name_mark"]

# Characters that are turned into a plain space before tokenization.
_SPACE_REPLACEMENTS: tuple[str, ...] = ("\t", "\n", "\r", '"', "«", "»", "“", "”")

# Latin look-alikes converted to Cyrillic inside mixed (Cyrillic) tokens only.
_HOMOGLYPH_MAP: dict[str, str] = {
    "a": "а",  # a -> а
    "b": "в",  # b -> в
    "c": "с",  # c -> с
    "e": "е",  # e -> е
    "h": "н",  # h -> н
    "k": "к",  # k -> к
    "m": "м",  # m -> м
    "o": "о",  # o -> о
    "p": "р",  # p -> р
    "t": "т",  # t -> т
    "x": "х",  # x -> х
    "y": "у",  # y -> у
}
_HOMOGLYPH_TABLE: dict[int, str] = str.maketrans(_HOMOGLYPH_MAP)

_CYRILLIC_RE = re.compile(r"[а-яё]")

# "4 x 1,5" / "4×1,5" -> "4х1,5": a Cyrillic х between digits.
_MULTIPLY_RE = re.compile(r"(?<=\d)\s*[×xх]\s*(?=\d)")

# Line breaks and whitespace runs inside the name/mark pair of a raw row.
_LINE_BREAKS_RE = re.compile(r"[\r\n]")
_WHITESPACE_RUN_RE = re.compile(r"\s+")


def _collapse_spaces(text: str) -> str:
    """Replace tabs/newlines/quotes with spaces and squeeze whitespace runs."""
    for char in _SPACE_REPLACEMENTS:
        text = text.replace(char, " ")
    return " ".join(text.split())


def _convert_token(token: str) -> str:
    """Map Latin look-alikes to Cyrillic only inside tokens holding a Cyrillic letter.

    Purely Latin/digit tokens (for example ``NSX250B``) are left untouched on purpose.
    """
    if not _CYRILLIC_RE.search(token):
        return token
    return token.translate(_HOMOGLYPH_TABLE)


def norm_text(s: str) -> str:
    """Normalize free-form text: case, ``ё``->``е``, homoglyphs and whitespace."""
    text = _collapse_spaces(s).lower().replace("ё", "е")
    # Fix the multiplication sign before tokenizing so that "4 x 1,5" becomes one token.
    text = _MULTIPLY_RE.sub("х", text)
    return " ".join(_convert_token(token) for token in text.split())


def numeric_tokens(s: str) -> set[str]:
    """Return normalized tokens of ``s`` that contain at least one digit."""
    tokens: set[str] = set()
    for token in norm_text(s).split():
        cleaned = token.rstrip(".,")
        if cleaned and any(char.isdigit() for char in cleaned):
            tokens.add(cleaned)
    return tokens


# Canonical unit names and every known spelling of them.
_UNIT_CANONICALS: dict[str, tuple[str, ...]] = {
    "шт": ("шт", "шт.", "штук", "штука"),
    "м": (
        "м",
        "м.",
        "п.м",
        "п.м.",
        "м.п",
        "м.п.",
        "пог.м",
        "пог.м.",
        "погонный метр",
    ),
    "кг": ("кг", "кг.", "килограмм"),
    "т": ("т", "т.", "тн", "тонн", "тонна"),
    "м2": ("м2", "м²", "м кв", "м.кв", "кв.м", "кв. м", "кв.м."),
    "м3": ("м3", "м³", "м куб", "м.куб", "куб.м", "куб.м.", "куб. м"),
    "компл": ("к-т", "компл", "компл.", "комплект"),
    "л": ("л", "л.", "литр"),
}

# A unit must not be glued to another word; digits around it are allowed.
_NOT_A_LETTER_BEFORE = r"(?<![^\W\d_])"
_NOT_A_LETTER_AFTER = r"(?![^\W\d_])"


def _build_unit_index() -> tuple[dict[str, str], list[tuple[re.Pattern[str], str]]]:
    """Build an exact-match lookup and regex patterns ordered longest spelling first."""
    entries: list[tuple[str, str]] = []
    for canonical, variants in _UNIT_CANONICALS.items():
        for variant in variants:
            normalized = norm_text(variant)
            if normalized:
                entries.append((normalized, canonical))

    # Longest spellings first so that "м2"/"кв. м" win over a plain "м".
    entries.sort(key=lambda entry: (-len(entry[0]), entry[0]))

    lookup = {variant: canonical for variant, canonical in entries}
    patterns = [
        (
            re.compile(f"{_NOT_A_LETTER_BEFORE}{re.escape(variant)}{_NOT_A_LETTER_AFTER}"),
            canonical,
        )
        for variant, canonical in entries
    ]
    return lookup, patterns


_UNIT_LOOKUP, _UNIT_PATTERNS = _build_unit_index()


def exact_unit(raw: str | None) -> str | None:
    """Известная единица только при полном совпадении без множителей и уточнений."""
    text = " ".join((raw or "").split())
    return _UNIT_LOOKUP.get(text.lower())


def norm_unit(raw: str | None) -> str | None:
    """Map a raw unit string onto its canonical form (``None`` when empty)."""
    if raw is None:
        return None

    text = norm_text(raw)
    if not text:
        return None

    exact = _UNIT_LOOKUP.get(text)
    if exact is not None:
        return exact

    # Mixed strings such as "118 шт. на стеллажах": look for a known unit inside.
    for pattern, canonical in _UNIT_PATTERNS:
        if pattern.search(text):
            return canonical

    return text


def _clean_name(text: str) -> str:
    """Turn line breaks into spaces and strip the name; quotes are kept as is."""
    return _LINE_BREAKS_RE.sub(" ", text).strip()


def _clean_mark(text: str) -> str | None:
    """Flatten tabs/line breaks of a mark, squeeze spaces and strip it."""
    flattened = _WHITESPACE_RUN_RE.sub(" ", text.replace("\t", " "))
    return flattened.strip() or None


def split_name_mark(s: str) -> tuple[str, str | None]:
    """Split ``"name<TAB>mark"`` into a name and an optional mark.

    Quotes are preserved on purpose: only tabs/line breaks become spaces here.
    """
    name_part, separator, mark_part = s.partition("\t")
    if not separator:
        return (_clean_name(name_part), None)
    return (_clean_name(name_part), _clean_mark(mark_part))

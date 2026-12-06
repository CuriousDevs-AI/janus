"""Fonts for the PDFs Janus draws with fpdf2 (report exports, quotations, e-sign certificates).

Noto Sans prints English and the rupee sign (₹); Noto Sans Devanagari is its fallback for Hindi,
Marathi and the like, and text shaping (uharfbuzz) joins conjuncts and matras as they are typed.
The fonts ship with the code in core/fonts (SIL Open Font License, licence files beside them), so
the API and the worker read the same files.

Without the fonts (a stripped install) the PDFs fall back to the Latin-1 core fonts as before:
rupees read "Rs." and other scripts are replaced. `text()` and `family()` say which applies.
"""

from functools import cache
from pathlib import Path
from typing import Any

from fpdf import FPDF

FONTS = Path(__file__).with_name("fonts")
MAIN = "NotoSans"
FALLBACK = "NotoSansDevanagari"
CORE = "Helvetica"

# Each family's regular and bold files; italic uses the upright faces (no italic is shipped).
_FILES = {
    MAIN: {"": "NotoSans-Regular.ttf", "B": "NotoSans-Bold.ttf"},
    FALLBACK: {"": "NotoSansDevanagari-Regular.ttf", "B": "NotoSansDevanagari-Bold.ttf"},
}

# For the core fonts only: Latin-1 has no rupee sign, dashes or curly quotes.
_SUBS = {
    "₹": "Rs.",
    "–": "-",
    "—": "-",
    "‘": "'",
    "’": "'",
    "“": '"',
    "”": '"',
    "…": "...",
    "•": "-",
    "×": "x",
}


@cache
def unicode() -> bool:
    """Whether the Unicode fonts are installed beside this file."""
    return all((FONTS / name).is_file() for faces in _FILES.values() for name in faces.values())


@cache
def shaping() -> bool:
    """Whether text shaping is available (uharfbuzz installed)."""
    try:
        import uharfbuzz  # type: ignore[import-untyped]  # noqa: F401
    except ImportError:
        return False
    return True


def family() -> str:
    """The family to pass to set_font: Noto Sans, or Helvetica without the fonts."""
    return MAIN if unicode() else CORE


def text(value: Any) -> str:
    """A value as the PDF can print it: as typed with the Unicode fonts; otherwise Latin-1, with
    the rupee sign as "Rs." and other scripts replaced."""
    out = str(value or "")
    if unicode():
        return out
    for a, b in _SUBS.items():
        out = out.replace(a, b)
    return out.encode("latin-1", "replace").decode("latin-1")


def setup(pdf: FPDF) -> str:
    """Registers the fonts on `pdf` (Devanagari as the fallback, shaping on when available) and
    returns the family to use. A no-op returning Helvetica without the fonts."""
    if not unicode():
        return CORE
    for name, faces in _FILES.items():
        for style in ("", "B", "I", "BI"):
            pdf.add_font(name, style, str(FONTS / faces["B" if "B" in style else ""]))
    pdf.set_fallback_fonts([FALLBACK], exact_match=False)
    if shaping():
        pdf.set_text_shaping(True)
    return MAIN

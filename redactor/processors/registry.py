"""扩展名到处理器的映射。"""

from __future__ import annotations

from pathlib import Path

from .common import UnsupportedFormatError
from .image import IMAGE_FORMATS, ImageProcessor
from .legacy import LEGACY_WORD_SUFFIXES, LegacyWordProcessor
from .ooxml import DocxProcessor, PptxProcessor
from .pdf import PdfProcessor
from .text import TEXT_SUFFIXES, TextProcessor
from .xlsx import XlsxProcessor

_TEXT = TextProcessor()
_DOCX = DocxProcessor()
_PPTX = PptxProcessor()
_XLSX = XlsxProcessor()
_PDF = PdfProcessor()
_IMAGE = ImageProcessor()
_LEGACY = LegacyWordProcessor()

_PROCESSORS = {
    **{suffix: _TEXT for suffix in TEXT_SUFFIXES},
    ".docx": _DOCX,
    ".pptx": _PPTX,
    ".xlsx": _XLSX,
    ".xlsm": _XLSX,
    ".pdf": _PDF,
    **{suffix: _IMAGE for suffix in IMAGE_FORMATS},
    **{suffix: _LEGACY for suffix in LEGACY_WORD_SUFFIXES},
}

SCAN_SUFFIXES = frozenset(_PROCESSORS)
REDACT_SUFFIXES = frozenset(_PROCESSORS)
RESTORE_SUFFIXES = frozenset(_PROCESSORS) - {".pdf"} - frozenset(IMAGE_FORMATS) - frozenset(LEGACY_WORD_SUFFIXES)


def get_processor(path: Path):
    suffix = path.suffix.lower()
    processor = _PROCESSORS.get(suffix)
    if processor is None:
        raise UnsupportedFormatError(f"不支持的格式: {suffix or '（无扩展名）'}")
    return processor

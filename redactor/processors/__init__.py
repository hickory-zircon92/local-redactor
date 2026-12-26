"""各文件格式的脱敏、扫描与还原处理器。"""

from .common import (
    FileOutcome,
    ProcessingError,
    UnsupportedFormatError,
    redact_path,
    restore_path,
    scan_path,
)
from .registry import LEGACY_WORD_SUFFIXES, REDACT_SUFFIXES, RESTORE_SUFFIXES, SCAN_SUFFIXES

__all__ = [
    "FileOutcome",
    "ProcessingError",
    "UnsupportedFormatError",
    "redact_path",
    "restore_path",
    "scan_path",
    "REDACT_SUFFIXES",
    "RESTORE_SUFFIXES",
    "SCAN_SUFFIXES",
    "LEGACY_WORD_SUFFIXES",
]

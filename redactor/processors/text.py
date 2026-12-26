"""纯文本类文件：保持原编码与换行。"""

from __future__ import annotations

import codecs
from pathlib import Path

from .common import FileOutcome, ProcessingError, atomic_output

TEXT_SUFFIXES = {
    ".txt",
    ".md",
    ".markdown",
    ".csv",
    ".tsv",
    ".json",
    ".jsonl",
    ".log",
    ".yaml",
    ".yml",
    ".xml",
    ".html",
    ".htm",
    ".sql",
    ".ini",
}


def decode_text(raw: bytes) -> tuple[str, str]:
    if raw.startswith(codecs.BOM_UTF8):
        encoding = "utf-8-sig"
    elif raw.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        encoding = "utf-16"
    else:
        try:
            return raw.decode("utf-8"), "utf-8"
        except UnicodeDecodeError:
            encoding = "gb18030"
    try:
        return raw.decode(encoding), encoding
    except UnicodeDecodeError as exc:
        raise ProcessingError("文本编码无法识别（已尝试 UTF-8、UTF-16、GB18030）") from exc


class TextProcessor:
    def _read(self, src: Path) -> tuple[str, str]:
        return decode_text(src.read_bytes())

    def scan(self, src: Path, engine) -> FileOutcome:
        text, _ = self._read(src)
        result = engine.process_text(text, allocate=False)
        return FileOutcome(counts=result.counts)

    def redact(self, src: Path, dst: Path, engine) -> FileOutcome:
        text, encoding = self._read(src)
        result = engine.process_text(text, allocate=True)
        with atomic_output(dst) as temp:
            temp.write_bytes(result.text.encode(encoding))
        return FileOutcome(counts=result.counts)

    def restore(self, src: Path, dst: Path, engine) -> FileOutcome:
        _, encoding = self._read(src)
        result = engine.restore_text(self._read(src)[0])
        with atomic_output(dst) as temp:
            temp.write_bytes(result.text.encode(encoding))
        return FileOutcome(counts=result.counts)

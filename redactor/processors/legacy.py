"""旧版 .doc/.wps：先由本机 WPS 转换为临时 DOCX，再走严格/普通 DOCX 处理流程。

输出为现代 .docx。转换只影响容器与部分兼容特性，正文由后续 DOCX 流程负责脱敏。
"""

from __future__ import annotations

import tempfile
from pathlib import Path

from ..errors import ProcessingError, UnsupportedFormatError
from ..legacy import convert_legacy_to_docx
from .common import FileOutcome
from .ooxml import DocxProcessor

LEGACY_WORD_SUFFIXES = {".doc", ".wps"}
_WPS_WARNING = "旧版文档已通过本机 WPS Writer 转换为 DOCX 后处理，输出为 .docx；复杂版式/域代码可能因格式转换略有差异。"


class LegacyWordProcessor:
    def _convert_and_run(self, src: Path, engine, mode: str, dst: Path | None = None) -> FileOutcome:
        if mode not in {"scan", "redact"}:
            raise UnsupportedFormatError("旧版文档输出为 .docx；请对生成的 .docx 使用 restore")
        with tempfile.TemporaryDirectory(prefix="local-redactor-wps-") as temp_dir:
            converted = Path(temp_dir) / "converted.docx"
            convert_legacy_to_docx(src, converted)
            if not converted.is_file():
                raise ProcessingError("WPS 转换未生成可读取的 DOCX")
            processor = DocxProcessor()
            if mode == "scan":
                outcome = processor.scan(converted, engine)
            else:
                assert dst is not None
                outcome = processor.redact(converted, dst, engine)
        outcome.warnings.insert(0, _WPS_WARNING)
        return outcome

    def scan(self, src: Path, engine) -> FileOutcome:
        return self._convert_and_run(src, engine, "scan")

    def redact(self, src: Path, dst: Path, engine) -> FileOutcome:
        return self._convert_and_run(src, engine, "redact", dst)

    def restore(self, src: Path, dst: Path, engine) -> FileOutcome:
        raise UnsupportedFormatError("旧版 .doc/.wps 不直接还原；脱敏输出为 .docx，请对 .docx 使用 restore")

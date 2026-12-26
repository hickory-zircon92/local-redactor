"""XLSX / XLSM：用 openpyxl 就地处理字符串单元格、批注和工作簿属性。"""

from __future__ import annotations

import zipfile
from collections import Counter
from pathlib import Path

import openpyxl
from openpyxl.comments import Comment

from .common import FileOutcome, ProcessingError, atomic_output

REDACTED_AUTHOR = "已脱敏"
_PROPS_TO_CLEAR = (
    "creator",
    "lastModifiedBy",
    "title",
    "subject",
    "description",
    "keywords",
    "category",
    "contentStatus",
    "identifier",
    "language",
)


def _zip_names(src: Path) -> list[str]:
    try:
        with zipfile.ZipFile(src, "r") as zf:
            return zf.namelist()
    except zipfile.BadZipFile as exc:
        raise ProcessingError("文件不是有效的 XLSX 压缩包（可能已损坏或扩展名不符）") from exc


def _zip_warnings(src: Path, *, strict: bool = False) -> list[str]:
    warnings: list[str] = []
    names = _zip_names(src)
    if strict:
        risky = any(
            name.lower().endswith("vbaproject.bin")
            or any(part in name.lower() for part in ("/media/", "/embeddings/", "/drawings/", "/charts/", "/pivotcache/", "/pivottables/"))
            for name in names
        )
        if risky:
            warnings.append("已按严格模式处理：图片、图表、嵌入对象、数据透视缓存与 VBA 宏不再写入输出；公式与超链接不保留，数值统一代号化。")
        return warnings
    if any(name.lower().endswith("vbaproject.bin") for name in names):
        warnings.append("文件含 VBA 宏（宏代码原样保留，未审计）")
    if any("/embeddings/" in name or "/drawings/" in name for name in names):
        warnings.append("文件含嵌入对象或图形（不随单元格文本脱敏，请人工检查）")
    return warnings


def _load(src: Path, *, strict: bool = False):
    keep_vba = src.suffix.lower() == ".xlsm" and not strict
    try:
        return openpyxl.load_workbook(src, data_only=False, keep_vba=keep_vba, keep_links=True)
    except Exception as exc:  # noqa: BLE001 - openpyxl 的异常类型较多
        raise ProcessingError(f"无法读取工作簿: {type(exc).__name__}: {exc}") from exc


def _transform_cell_text(text: str, engine, counts: Counter[str], mode: str) -> str:
    if mode == "scan":
        result = engine.process_text(text, allocate=False)
    elif mode == "redact":
        result = engine.process_text(text, allocate=True)
    else:
        result = engine.restore_text(text)
    counts.update(result.counts)
    return result.text


def _process(src: Path, dst: Path | None, engine, mode: str) -> FileOutcome:
    strict_redact = bool(engine.config.strict and mode == "redact" and dst is not None)
    warnings = _zip_warnings(src, strict=strict_redact)
    counts: Counter[str] = Counter()
    wb = _load(src, strict=strict_redact)
    try:
        for ws in wb.worksheets:
            if strict_redact:
                # openpyxl 保存时会写出的非单元格载体全部清空，避免只清正文却残留图片/图表。
                for attr in ("_images", "_charts", "_hyperlinks", "_pivots", "_shapes"):
                    if hasattr(ws, attr):
                        try:
                            setattr(ws, attr, [])
                        except Exception:  # noqa: BLE001
                            pass
            for row in ws.iter_rows():
                for cell in row:
                    value = cell.value
                    if strict_redact and cell.hyperlink is not None:
                        try:
                            cell._hyperlink = None
                        except Exception:  # noqa: BLE001
                            pass
                    if strict_redact and cell.data_type == "f":
                        # 公式本身可能包含单位名称、单元格文本或敏感数值；连公式一起代号化。
                        original_formula = str(value)
                        token = engine.mapping.token_for("公式", original_formula, forbidden_text=original_formula)
                        counts["公式"] += 1
                        cell.value = token
                        continue
                    if isinstance(value, str) and cell.data_type != "f":
                        new_value = _transform_cell_text(value, engine, counts, mode)
                        if dst is not None and new_value != value:
                            cell.value = new_value
                    elif isinstance(value, (int, float)) and not isinstance(value, bool) and cell.data_type == "n":
                        # 手机号等常被存成数值；仅当完整数值命中规则时才替换为文本占位符。
                        if isinstance(value, float):
                            if strict_redact:
                                numeric_text = repr(value)
                                if "e" in numeric_text.lower():
                                    numeric_text = format(value, "f").rstrip("0").rstrip(".")
                            elif not value.is_integer() or abs(value) >= 1e16:
                                numeric_text = None
                            else:
                                numeric_text = str(int(value))
                        else:
                            numeric_text = str(value)
                        if numeric_text is not None:
                            new_value = _transform_cell_text(numeric_text, engine, counts, mode)
                            if dst is not None and new_value != numeric_text:
                                cell.value = new_value
                    if cell.comment is not None and isinstance(cell.comment.text, str):
                        old = cell.comment.text
                        new = _transform_cell_text(old, engine, counts, mode)
                        if dst is not None and new != old:
                            if mode == "redact":
                                width = getattr(cell.comment, "width", 144)
                                height = getattr(cell.comment, "height", 79)
                                cell.comment = Comment(new, REDACTED_AUTHOR, width=width, height=height)
                            else:
                                cell.comment.text = new
                    if dst is not None and mode == "redact" and engine.config.scrub_metadata and cell.comment is not None:
                        if cell.comment.author != REDACTED_AUTHOR:
                            width = getattr(cell.comment, "width", 144)
                            height = getattr(cell.comment, "height", 79)
                            cell.comment = Comment(cell.comment.text, REDACTED_AUTHOR, width=width, height=height)
            for part_name in ("oddHeader", "oddFooter", "evenHeader", "evenFooter", "firstHeader", "firstFooter"):
                part = getattr(ws, part_name, None)
                if part is None:
                    continue
                for side in ("left", "center", "right"):
                    piece = getattr(part, side, None)
                    if piece is None or not isinstance(piece.text, str) or not piece.text:
                        continue
                    old = piece.text
                    new = _transform_cell_text(old, engine, counts, mode)
                    if dst is not None and new != old:
                        piece.text = new
        if dst is not None:
            if strict_redact:
                # 清除可能包含单位名/路径的自定义属性、定义名称、外部链接与剩余宏归档。
                try:
                    wb.defined_names.clear()
                except Exception:  # noqa: BLE001
                    pass
                try:
                    wb._external_links = []
                except Exception:  # noqa: BLE001
                    pass
                try:
                    wb.custom_doc_props.props.clear()
                except Exception:  # noqa: BLE001
                    pass
                try:
                    wb.vba_archive = None
                except Exception:  # noqa: BLE001
                    pass
            if mode == "redact" and engine.config.scrub_metadata:
                for attr in _PROPS_TO_CLEAR:
                    if hasattr(wb.properties, attr):
                        try:
                            setattr(wb.properties, attr, "")
                        except AttributeError:
                            pass
            with atomic_output(dst) as temp:
                wb.save(temp)
    finally:
        wb.close()
    return FileOutcome(counts=counts, warnings=warnings)


class XlsxProcessor:
    def scan(self, src: Path, engine) -> FileOutcome:
        return _process(src, None, engine, "scan")

    def redact(self, src: Path, dst: Path, engine) -> FileOutcome:
        return _process(src, dst, engine, "redact")

    def restore(self, src: Path, dst: Path, engine) -> FileOutcome:
        return _process(src, dst, engine, "restore")

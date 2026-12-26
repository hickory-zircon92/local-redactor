"""PDF：仅对可提取文字层做不可逆的物理遮盖（PyMuPDF redaction）。

限制是刻意 fail-closed 的：没有文字层的疑似扫描页会直接中止，不生成
看似“已脱敏”实则未处理的输出。PDF 不支持还原。
"""

from __future__ import annotations

import io
from collections import Counter
from pathlib import Path

import pymupdf
from PIL import Image

from .common import FileOutcome, ProcessingError, UnsupportedFormatError, atomic_output

PDF_WARNING = "PDF 仅对可提取文字层做不可逆物理遮盖；图片、印章、手写等像素内容不处理，发布前请人工复核。"
PDF_STRICT_WARNING = (
    "严格 PDF 模式：文字层页面保留可编辑文字并物理遮盖敏感内容，同时移除全部位图与彩色矢量图形；"
    "扫描/图像页丢弃原始像素后仅按 OCR 结果重排为洁净文字图，原字体版式丢失。PDF 不可还原，外发前请人工逐页复核。"
)


def _open(src: Path):
    try:
        doc = pymupdf.open(src)
    except Exception as exc:  # noqa: BLE001 - PyMuPDF 异常类型较多
        raise ProcessingError(f"无法打开 PDF: {type(exc).__name__}: {exc}") from exc
    if not doc.is_pdf:
        doc.close()
        raise ProcessingError("文件不是有效的 PDF")
    if doc.needs_pass:
        doc.close()
        raise ProcessingError("PDF 已加密，当前版本不支持解密处理")
    return doc


def _page_is_image_only(page) -> bool:
    if page.get_images(full=True):
        return True
    # 矢量扫描/纯图片页面也可能没有位图 XObject，检查可见绘图对象。
    try:
        return len(page.get_drawings()) >= 1
    except Exception:  # noqa: BLE001
        return False


def _is_raster_page(page) -> bool:
    """判断页面是否以整页扫描图为主（即使带隐藏 OCR 文字层也按图像页处理）。"""

    try:
        infos = page.get_image_info()
    except Exception:  # noqa: BLE001
        infos = []
    page_area = abs(page.rect.width * page.rect.height)
    if page_area <= 0:
        return False
    covered = 0.0
    for info in infos:
        bbox = pymupdf.Rect(info.get("bbox", (0, 0, 0, 0))) & page.rect
        area = abs(bbox.width * bbox.height)
        if area / page_area >= 0.45:
            return True
        covered += area
    if covered / page_area >= 0.55:
        return True
    return not page.get_text("text").strip() and _page_is_image_only(page)


def _is_colored(value) -> bool:
    if not value or not isinstance(value, (tuple, list)):
        return False
    channels = list(value[:3])
    if len(channels) < 3:
        return False
    return max(channels) - min(channels) > 0.08


def _ocr_page(page, engine, *, allocate: bool):
    """把 PDF 页渲染成位图后 OCR；只返回重绘的洁净图与计数。"""

    from ..ocr import ocr_image, render_redacted_boxes

    pix = page.get_pixmap(dpi=220, alpha=False, colorspace=pymupdf.csRGB)
    image = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
    boxes = ocr_image(image)
    canvas, counts = render_redacted_boxes(boxes, image.width, image.height, engine, allocate=allocate)
    return canvas, counts, len(boxes)


class PdfProcessor:
    def scan(self, src: Path, engine) -> FileOutcome:
        counts: Counter[str] = Counter()
        strict = engine.config.strict
        warnings: list[str] = [PDF_STRICT_WARNING if strict else PDF_WARNING]
        doc = _open(src)
        try:
            has_text = False
            for number, page in enumerate(doc, 1):
                if strict and _is_raster_page(page):
                    _, page_counts, box_count = _ocr_page(page, engine, allocate=False)
                    counts.update(page_counts)
                    warnings.append(f"第 {number} 页疑似扫描/图像页，strict 模式将 OCR 重建为洁净文字图（识别到 {box_count} 个文本框）。")
                    continue
                text = page.get_text("text")
                if text.strip():
                    has_text = True
                    counts.update(engine.process_text(text, allocate=False).counts)
                    if strict and (page.get_images(full=True) or page.get_drawings()):
                        warnings.append(f"第 {number} 页为文字层页面且含图形/图片，strict 脱敏时会移除这些视觉元素。")
                elif _page_is_image_only(page):
                    if strict:
                        warnings.append(f"第 {number} 页没有可提取文字且含图像/矢量内容，strict 模式可能得到空白重建页，请人工检查。")
                    else:
                        warnings.append(f"第 {number} 页没有可提取文字层且含图像/矢量内容，可能是扫描件，无法用本工具脱敏。")
            if not has_text:
                warnings.append("整个 PDF 没有可提取文字层。" if not strict else "整个 PDF 没有可复制的文字层；扫描页将依赖 OCR 重建。")
        finally:
            doc.close()
        return FileOutcome(counts=counts, warnings=warnings)

    def redact(self, src: Path, dst: Path, engine) -> FileOutcome:
        if engine.config.strict:
            return self._redact_strict(src, dst, engine)
        counts: Counter[str] = Counter()
        warnings: list[str] = [PDF_WARNING]
        originals_by_page: dict[int, list[str]] = {}
        doc = _open(src)
        try:
            for number, page in enumerate(doc, 1):
                text = page.get_text("text")
                if not text.strip():
                    if _page_is_image_only(page):
                        raise ProcessingError(
                            f"PDF 第 {number} 页没有可提取文字层且含图像/矢量内容（疑似扫描件），"
                            "本工具不做 OCR，已中止且未生成输出"
                        )
                    continue
                result = engine.process_text(text, allocate=False)
                counts.update(result.counts)
                if not result.detections:
                    continue
                originals: list[str] = []
                for detection in result.detections:
                    if detection.original not in originals:
                        originals.append(detection.original)
                for original in originals:
                    rects = page.search_for(original)
                    if not rects:
                        raise ProcessingError(
                            f"PDF 第 {number} 页检测到敏感内容但无法精确定位（可能跨行或被拆散），已中止且未生成输出"
                        )
                    seen: set[tuple[float, ...]] = set()
                    for rect in rects:
                        key = (rect.x0, rect.y0, rect.x1, rect.y1)
                        if key in seen:
                            continue
                        seen.add(key)
                        page.add_redact_annot(rect, fill=(0, 0, 0))
                ok = page.apply_redactions(
                    images=pymupdf.PDF_REDACT_IMAGE_PIXELS,
                    graphics=pymupdf.PDF_REDACT_LINE_ART_NONE,
                    text=pymupdf.PDF_REDACT_TEXT_REMOVE,
                )
                if not ok:
                    raise ProcessingError(f"PDF 第 {number} 页物理遮盖失败，已中止且未生成输出")
                originals_by_page[number] = originals

            try:
                attachments = list(doc.embfile_names())
            except Exception:  # noqa: BLE001
                attachments = []
            if attachments:
                for name in attachments:
                    try:
                        doc.embfile_del(name)
                    except Exception as exc:  # noqa: BLE001
                        raise ProcessingError("PDF 含嵌入附件但无法移除，已中止且未生成输出") from exc
                warnings.append(f"已移除 {len(attachments)} 个 PDF 嵌入附件（附件内容不会被脱敏）。")

            if engine.config.scrub_metadata:
                doc.set_metadata({})
                try:
                    doc.del_xml_metadata()
                except Exception:  # noqa: BLE001 - 没有 XMP 元数据时会失败，可忽略
                    pass

            with atomic_output(dst) as temp:
                doc.save(temp, garbage=3, deflate=True)
                # 保存后重新打开，确认原文已从文字层消失；验证失败则不落最终文件。
                check = pymupdf.open(temp)
                try:
                    for number, originals in originals_by_page.items():
                        new_text = check[number - 1].get_text("text")
                        for original in originals:
                            if original in new_text:
                                raise ProcessingError(f"PDF 第 {number} 页脱敏后校验失败，已丢弃输出")
                finally:
                    check.close()
        finally:
            doc.close()
        return FileOutcome(counts=counts, warnings=warnings)

    def _redact_strict(self, src: Path, dst: Path, engine) -> FileOutcome:
        counts: Counter[str] = Counter()
        warnings: list[str] = [PDF_STRICT_WARNING]
        originals_by_page: dict[int, list[str]] = {}
        source = _open(src)
        output = pymupdf.open()
        try:
            for number, page in enumerate(source, 1):
                if _is_raster_page(page):
                    # 扫描页：不复制任何原始页面对象，只把 OCR 后脱敏重绘的洁净图插入新页。
                    canvas, page_counts, box_count = _ocr_page(page, engine, allocate=True)
                    counts.update(page_counts)
                    buffer = io.BytesIO()
                    canvas.save(buffer, format="PNG")
                    clean_page = output.new_page(width=page.rect.width, height=page.rect.height)
                    clean_page.insert_image(clean_page.rect, stream=buffer.getvalue())
                    warnings.append(f"第 {number} 页为扫描/图像页：已丢弃原始像素并 OCR 重建（{box_count} 个文本框），原字体、红头、印章、签名、照片均不保留。")
                    if box_count == 0:
                        warnings.append(f"第 {number} 页 OCR 未识别到任何文字，重建结果为空白页。")
                    continue

                # 文字层页面：逐页复制到全新文档（不带原注释、链接、附件等），再做物理遮盖。
                output.insert_pdf(source, from_page=number - 1, to_page=number - 1, links=False, annots=False, widgets=False)
                new_page = output[-1]
                text = new_page.get_text("text")
                result = engine.process_text(text, allocate=False)
                counts.update(result.counts)
                originals: list[str] = []
                for detection in result.detections:
                    if detection.original not in originals:
                        originals.append(detection.original)
                for original in originals:
                    rects = new_page.search_for(original)
                    if not rects:
                        raise ProcessingError(
                            f"PDF 第 {number} 页检测到敏感内容但无法精确定位（可能跨行或被拆散），已中止且未生成输出"
                        )
                    for rect in rects:
                        new_page.add_redact_annot(rect, fill=(0, 0, 0))
                # 严格模式默认移除全部位图与彩色矢量图形（红头、印章、水印、Logo、照片等）。
                removed_graphics = 0
                for info in new_page.get_image_info():
                    rect = pymupdf.Rect(info.get("bbox", (0, 0, 0, 0))) & new_page.rect
                    if rect.is_empty or rect.is_infinite:
                        continue
                    new_page.add_redact_annot(rect, fill=(1, 1, 1))
                    removed_graphics += 1
                try:
                    drawings = new_page.get_drawings()
                except Exception:  # noqa: BLE001
                    drawings = []
                for drawing in drawings:
                    if not (_is_colored(drawing.get("fill")) or _is_colored(drawing.get("color"))):
                        continue
                    rect = pymupdf.Rect(drawing.get("rect", (0, 0, 0, 0))) & new_page.rect
                    if rect.is_empty or rect.is_infinite:
                        continue
                    new_page.add_redact_annot(rect, fill=(1, 1, 1))
                    removed_graphics += 1
                if not originals and removed_graphics == 0:
                    continue
                ok = new_page.apply_redactions(
                    images=pymupdf.PDF_REDACT_IMAGE_REMOVE,
                    graphics=pymupdf.PDF_REDACT_LINE_ART_REMOVE_IF_TOUCHED,
                    text=pymupdf.PDF_REDACT_TEXT_REMOVE,
                )
                if not ok:
                    raise ProcessingError(f"PDF 第 {number} 页严格模式物理清理失败，已中止且未生成输出")
                if originals:
                    originals_by_page[number] = originals
                if removed_graphics:
                    warnings.append(f"第 {number} 页为文字层页面：已移除/遮盖 {removed_graphics} 个位图或彩色矢量图形区域，并保留其余文字排版。")

            output.set_metadata({})
            try:
                output.del_xml_metadata()
            except Exception:  # noqa: BLE001
                pass
            with atomic_output(dst) as temp:
                output.save(temp, garbage=4, deflate=True, clean=True)
                check = pymupdf.open(temp)
                try:
                    for number, originals in originals_by_page.items():
                        new_text = check[number - 1].get_text("text")
                        for original in originals:
                            if original in new_text:
                                raise ProcessingError(f"PDF 第 {number} 页脱敏后校验失败，已丢弃输出")
                        # 图文页若仍能被判定为整页扫描图，说明清理不彻底或 OCR 页未正确重建。
                        if check[number - 1].get_images(full=True):
                            raise ProcessingError(f"PDF 第 {number} 页清理后仍残留位图，已丢弃输出")
                finally:
                    check.close()
        finally:
            source.close()
            output.close()
        return FileOutcome(counts=counts, warnings=warnings)

    def restore(self, src: Path, dst: Path, engine) -> FileOutcome:
        raise UnsupportedFormatError("PDF 脱敏是不可逆物理遮盖，不能还原；可还原格式为文本、DOCX、XLSX、PPTX")

"""严格模式的 OCR 重建：丢弃原始像素，只用识别出的文字重新绘制洁净图像。

为什么不是“在原图上盖黑块”：红头、公章、签名、二维码、水印、照片等都可能
不在文字识别结果里。只要保留原始像素就有漏删风险。本模块的隐私保证来自
“原始像素一个都不保留”，因此 OCR 漏识别的内容会丢失，而不会以原图形式泄露。

代价：重建稿使用系统中文字体，不保留原字体/颜色/图片/纸张纹理，只按 OCR
文本框的近似位置重排；OCR 识别错误也可能影响文字。输出是一次性的，不能还原。
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from .engine import RedactionEngine
from .errors import ProcessingError

OCR_WARNING = (
    "OCR 重建模式：已丢弃原始图片像素，仅将识别出的文字脱敏后用标准中文字体重绘；"
    "原字体、颜色、红头、印章、签名、二维码、水印、照片均不保留，位置仅为近似还原。"
    "OCR 可能误识别或漏行，外发前请人工逐页核对重建稿。"
)

_FONT_CANDIDATES = (
    r"C:\Windows\Fonts\msyh.ttc",
    r"C:\Windows\Fonts\simsun.ttc",
    r"C:\Windows\Fonts\simhei.ttf",
    r"C:\Windows\Fonts\simfang.ttf",
    r"C:\Windows\Fonts\simkai.ttf",
)


@lru_cache(maxsize=1)
def _ocr_engine():
    try:
        from rapidocr_onnxruntime import RapidOCR
    except Exception as exc:  # noqa: BLE001
        raise ProcessingError("OCR 组件 rapidocr_onnxruntime 不可用，无法处理扫描件或图片") from exc
    try:
        return RapidOCR()
    except Exception as exc:  # noqa: BLE001
        raise ProcessingError(f"OCR 模型初始化失败: {type(exc).__name__}: {exc}") from exc


@lru_cache(maxsize=1)
def _font_path() -> str:
    for candidate in _FONT_CANDIDATES:
        if Path(candidate).is_file():
            return candidate
    raise ProcessingError("系统中未找到可用于重建的中文字体（微软雅黑/宋体/黑体等）")


@lru_cache(maxsize=64)
def _font(size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(_font_path(), size=size)


@dataclass(frozen=True)
class OcrBox:
    text: str
    score: float
    x0: float
    y0: float
    x1: float
    y1: float

    @property
    def height(self) -> float:
        return self.y1 - self.y0

    @property
    def width(self) -> float:
        return self.x1 - self.x0

    @property
    def cy(self) -> float:
        return (self.y0 + self.y1) / 2


@dataclass
class OcrLine:
    boxes: list[OcrBox]

    @property
    def x0(self) -> float:
        return min(box.x0 for box in self.boxes)

    @property
    def y0(self) -> float:
        return min(box.y0 for box in self.boxes)

    @property
    def height(self) -> float:
        return max(box.height for box in self.boxes)

    @property
    def text(self) -> str:
        pieces: list[str] = []
        previous: OcrBox | None = None
        for box in self.boxes:
            if previous is not None:
                gap = box.x0 - previous.x1
                if gap > max(8.0, 0.8 * self.height):
                    pieces.append("  ")
                elif pieces and pieces[-1][-1:].isascii() and pieces[-1][-1:].isalnum() and box.text[:1].isascii() and box.text[:1].isalnum():
                    pieces.append(" ")
            pieces.append(box.text)
            previous = box
        return "".join(pieces).strip()


def _run_ocr_bgr(image_bgr: np.ndarray) -> list[OcrBox]:
    engine = _ocr_engine()
    try:
        raw = engine(image_bgr)
    except Exception as exc:  # noqa: BLE001
        raise ProcessingError(f"OCR 识别失败: {type(exc).__name__}: {exc}") from exc
    # rapidocr_onnxruntime 1.4.x 返回 (result, elapse)；空结果时 result 可能为 None。
    result = raw[0] if isinstance(raw, tuple) else raw
    boxes: list[OcrBox] = []
    if not result:
        return boxes
    for item in result:
        try:
            points, text, score = item[0], str(item[1]), float(item[2])
            xs = [float(p[0]) for p in points]
            ys = [float(p[1]) for p in points]
        except (IndexError, TypeError, ValueError):
            continue
        text = text.strip()
        if not text:
            continue
        boxes.append(OcrBox(text=text, score=score, x0=min(xs), y0=min(ys), x1=max(xs), y1=max(ys)))
    return boxes


def ocr_image(image: Image.Image) -> list[OcrBox]:
    rgb = image.convert("RGB")
    array = np.asarray(rgb, dtype=np.uint8)
    bgr = np.ascontiguousarray(array[:, :, ::-1])
    return _run_ocr_bgr(bgr)


def ocr_png_bytes(png_bytes: bytes) -> list[OcrBox]:
    import io

    with Image.open(io.BytesIO(png_bytes)) as image:
        return ocr_image(image)


def group_lines(boxes: list[OcrBox]) -> list[OcrLine]:
    """把同一水平行、彼此靠近的 OCR 文本框合并为一行，便于整体识别跨框敏感项。"""

    if not boxes:
        return []
    ordered = sorted(boxes, key=lambda b: (b.cy, b.x0))
    groups: list[list[OcrBox]] = []
    centers: list[float] = []
    heights: list[float] = []
    for box in ordered:
        placed = False
        if groups:
            last_center = centers[-1]
            tolerance = max(6.0, 0.55 * min(box.height, heights[-1]))
            if abs(box.cy - last_center) <= tolerance:
                groups[-1].append(box)
                centers[-1] = (last_center * (len(groups[-1]) - 1) + box.cy) / len(groups[-1])
                heights[-1] = max(heights[-1], box.height)
                placed = True
        if not placed:
            groups.append([box])
            centers.append(box.cy)
            heights.append(box.height)
    lines = [OcrLine(sorted(group, key=lambda b: b.x0)) for group in groups]
    return lines


def _draw_fitted(draw: ImageDraw.ImageDraw, text: str, x: float, y: float, max_width: float, start_size: int) -> None:
    """优先保持近似字号，必要时缩小；极小空间下按字折行，宁可多行也不截断。"""

    if not text:
        return
    size = max(10, min(96, start_size))
    font = _font(size)
    while size > 10 and draw.textlength(text, font=font) > max_width:
        size -= 1
        font = _font(size)
    if draw.textlength(text, font=font) <= max_width:
        draw.text((x, y), text, font=font, fill=(0, 0, 0))
        return
    # 极小字号仍放不下：按字符折行，行距约为字号 1.25 倍。
    line = ""
    cursor_y = y
    for char in text:
        candidate = line + char
        if line and draw.textlength(candidate, font=font) > max_width:
            draw.text((x, cursor_y), line, font=font, fill=(0, 0, 0))
            cursor_y += size * 1.25
            line = char
        else:
            line = candidate
    if line:
        draw.text((x, cursor_y), line, font=font, fill=(0, 0, 0))


def render_redacted_boxes(boxes: list[OcrBox], width: int, height: int, engine: RedactionEngine, *, allocate: bool):
    """把 OCR 文本框按原位置近似重绘；allocate=False 时只统计（用于 scan）。"""

    from collections import Counter

    lines = group_lines(boxes)
    canvas = Image.new("RGB", (width, height), "white")
    draw = ImageDraw.Draw(canvas)
    counts: Counter[str] = Counter()
    margin = max(8, int(width * 0.015))
    for line in lines:
        raw_text = line.text
        if not raw_text:
            continue
        result = engine.process_text(raw_text, allocate=allocate)
        counts.update(result.counts)
        if not allocate:
            continue
        max_width = max(20, width - line.x0 - margin)
        start_size = max(10, int(round(line.height * 0.88)))
        _draw_fitted(draw, result.text, line.x0, line.y0, max_width, start_size)
    return canvas, counts


def reconstruct_redacted(image: Image.Image, engine: RedactionEngine):
    """对图像做 OCR → 规则脱敏 → 重绘。返回 (新图, 命中计数)。"""

    rgb = image.convert("RGB")
    width, height = rgb.size
    boxes = ocr_image(rgb)
    canvas, counts = render_redacted_boxes(boxes, width, height, engine, allocate=True)
    return canvas, counts

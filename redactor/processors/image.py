"""照片/截图/扫描图片：严格模式下 OCR 识别后重绘为脱敏的洁净图像，不保留任何原始像素。"""

from __future__ import annotations

from pathlib import Path

from PIL import Image, UnidentifiedImageError

from ..ocr import OCR_WARNING, ocr_image, reconstruct_redacted, render_redacted_boxes
from .common import FileOutcome, ProcessingError, UnsupportedFormatError, atomic_output

IMAGE_FORMATS = {
    ".png": "PNG",
    ".jpg": "JPEG",
    ".jpeg": "JPEG",
    ".bmp": "BMP",
    ".webp": "WEBP",
    ".tif": "TIFF",
    ".tiff": "TIFF",
}


def _open_image(src: Path) -> Image.Image:
    try:
        image = Image.open(src)
        image.load()
        return image
    except (UnidentifiedImageError, OSError) as exc:
        raise ProcessingError(f"无法读取图像: {type(exc).__name__}") from exc


class ImageProcessor:
    def scan(self, src: Path, engine) -> FileOutcome:
        with _open_image(src) as image:
            if getattr(image, "n_frames", 1) > 1:
                raise ProcessingError("多页/动图图像暂不支持，请先转为多页 PDF 或逐页导出为单张图片")
            rgb = image.convert("RGB")
            boxes = ocr_image(rgb)
            _, counts = render_redacted_boxes(boxes, rgb.width, rgb.height, engine, allocate=False)
        warnings = [OCR_WARNING]
        if not boxes:
            warnings.append("OCR 未识别到文字；脱敏时将输出空白洁净图（不保留原始像素）。")
        return FileOutcome(counts=counts, warnings=warnings)

    def redact(self, src: Path, dst: Path, engine) -> FileOutcome:
        fmt = IMAGE_FORMATS[src.suffix.lower()]
        with _open_image(src) as image:
            if getattr(image, "n_frames", 1) > 1:
                raise ProcessingError("多页/动图图像暂不支持，请先转为多页 PDF 或逐页导出为单张图片")
            canvas, counts = reconstruct_redacted(image, engine)
        warnings = [OCR_WARNING]
        if not counts:
            warnings.append("OCR 未识别到可脱敏文字；输出为仅含识别文字的洁净重建图，原始像素已全部丢弃。")
        options = {}
        if fmt in {"JPEG", "WEBP"}:
            options["quality"] = 95
            options["subsampling"] = 0
        with atomic_output(dst) as temp:
            canvas.save(temp, format=fmt, **options)
        return FileOutcome(counts=counts, warnings=warnings)

    def restore(self, src: Path, dst: Path, engine) -> FileOutcome:
        raise UnsupportedFormatError("OCR 重建图已丢弃原始像素，只能保留重建后的文字，不能还原原图")

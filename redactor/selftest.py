"""打包后自检：仅在设置 REDACTOR_SELFTEST_OUTPUT 环境变量时由 gui.main 调用。

用合成文本与合成图片实际跑通：规则加载、严格文本脱敏/还原、RapidOCR 模型加载与图片重建。
不读取用户文档，不联网。结果写入 JSON 文件，便于无控制台的 windowed exe 验证。
"""

from __future__ import annotations

import io
import json
import tempfile
import traceback
from pathlib import Path


def run_selftest(output_path: str | Path) -> bool:
    from PIL import Image, ImageDraw, ImageFont

    from . import __version__
    from .gui_service import STRICT_CONFIG, TERMS_DIR, InputFile, count_terms, redact_files, restore_files, scan_files

    report: dict = {"version": __version__, "success": False, "checks": {}, "errors": []}
    try:
        report["config"] = str(STRICT_CONFIG)
        report["terms_dir"] = str(TERMS_DIR)
        report["terms_counts"] = count_terms(TERMS_DIR)
        report["checks"]["config_exists"] = STRICT_CONFIG.is_file()
        if not STRICT_CONFIG.is_file():
            report["errors"].append("规则文件不存在")
        with tempfile.TemporaryDirectory(prefix="local-redactor-selftest-") as td:
            root = Path(td)
            original = "某政发〔2026〕12号\n联系电话：13800138000\n日期：2026年12月26日\n预算金额：12345.67元\n"
            src = root / "合成测试.txt"
            src.write_text(original, encoding="utf-8")
            item = InputFile(src)
            scan = scan_files([item], STRICT_CONFIG)
            report["checks"]["scan_status"] = scan[0].status
            report["checks"]["scan_counts"] = scan[0].counts
            expected = {"文号": 1, "手机号": 1, "日期": 1, "金额": 1}
            report["checks"]["scan_ok"] = scan[0].status == "ok" and all(scan[0].counts.get(k) == v for k, v in expected.items())
            out_dir = root / "out"
            map_dir = root / "map"
            red = redact_files([item], STRICT_CONFIG, out_dir, map_dir)
            redacted_text = (out_dir / src.name).read_text(encoding="utf-8") if red[0].status == "ok" else ""
            report["checks"]["redact_status"] = red[0].status
            report["checks"]["redact_counts"] = red[0].counts
            report["checks"]["redact_ok"] = bool(red[0].status == "ok" and "13800138000" not in redacted_text and "2026年12月26日" not in redacted_text and "12345.67" not in redacted_text and "某政发" not in redacted_text and "【手机号_" in redacted_text and (map_dir / "mapping.json").is_file())
            restored = restore_files([InputFile(out_dir / src.name)], STRICT_CONFIG, map_dir, root / "restored")
            restored_text = (root / "restored" / src.name).read_text(encoding="utf-8") if restored[0].status == "ok" else ""
            report["checks"]["restore_status"] = restored[0].status
            report["checks"]["restore_ok"] = restored_text == original

            # OCR 真实模型自检（合成白底黑字图片）
            font_candidates = [r"C:\Windows\Fonts\msyh.ttc", r"C:\Windows\Fonts\simsun.ttc", r"C:\Windows\Fonts\simhei.ttf"]
            font_path = next((p for p in font_candidates if Path(p).is_file()), None)
            if font_path is None:
                report["errors"].append("缺少中文字体，无法执行 OCR 自检")
            else:
                image = Image.new("RGB", (760, 150), "white")
                draw = ImageDraw.Draw(image)
                draw.text((30, 42), "联系电话：13800138000", font=ImageFont.truetype(font_path, 38), fill="black")
                image_path = root / "合成图片.png"
                image.save(image_path)
                ocr_result = redact_files([InputFile(image_path)], STRICT_CONFIG, root / "ocr_out", None)
                report["checks"]["ocr_status"] = ocr_result[0].status
                report["checks"]["ocr_counts"] = ocr_result[0].counts
                report["checks"]["ocr_error"] = ocr_result[0].error
                rebuilt_path = root / "ocr_out" / image_path.name
                ocr_ok = ocr_result[0].status == "ok" and rebuilt_path.is_file() and sum(ocr_result[0].counts.values()) >= 1
                report["checks"]["ocr_ok"] = bool(ocr_ok)
                if ocr_ok:
                    with Image.open(rebuilt_path) as rebuilt:
                        extrema = rebuilt.convert("RGB").getextrema()
                        report["checks"]["ocr_rebuilt_grayscale"] = all(ch == extrema[0] for ch in extrema)
            report["checks"]["wps_legacy_note"] = "旧版 .doc/.wps 需要目标电脑已安装 WPS Writer，本自检不自动启动 WPS"
        bool_keys = [k for k, v in report["checks"].items() if isinstance(v, bool)]
        report["success"] = bool(report["checks"].get("config_exists")) and all(report["checks"][k] for k in bool_keys if k not in {"ocr_rebuilt_grayscale"})
    except Exception as exc:  # noqa: BLE001
        report["errors"].append(f"{type(exc).__name__}: {exc}")
        report["traceback"] = traceback.format_exc()
    target = Path(output_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return bool(report["success"])

"""旧版 .doc/.wps：通过本机 WPS Writer 自动化接口实机测试（合成样本）。"""

from __future__ import annotations

from pathlib import Path

import pytest
from docx import Document

from redactor.config import load_config
from redactor.engine import RedactionEngine
from redactor.mapping import MappingStore
from redactor.processors import redact_path, restore_path, scan_path

try:
    import win32com.client

    _HAS_WIN32 = True
except Exception:  # noqa: BLE001
    _HAS_WIN32 = False

pytestmark = pytest.mark.skipif(not _HAS_WIN32, reason="仅 Windows + pywin32 + 本机 WPS Writer 可用")


def _create_wps_legacy(path: Path, text: str) -> None:
    app = None
    document = None
    try:
        app = win32com.client.DispatchEx("KWPS.Application")
        app.Visible = False
        app.DisplayAlerts = 0
        try:
            app.AutomationSecurity = 3
        except Exception:  # noqa: BLE001
            pass
        document = app.Documents.Add()
        document.Content.Text = text
        document.SaveAs2(str(path), FileFormat=0)
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"当前环境无法通过 WPS 生成旧版测试样本: {type(exc).__name__}")
    finally:
        if document is not None:
            try:
                document.Close(False)
            except Exception:  # noqa: BLE001
                pass
            document = None
        if app is not None:
            try:
                app.Quit()
            except Exception:  # noqa: BLE001
                pass
            app = None


def _engine(rules_path: Path, mapping_path: Path | None = None, *, allocate: bool = True) -> RedactionEngine:
    config = load_config(rules_path.parent / "strict-gov.yaml")
    mapping = MappingStore(config.token, mapping_path) if mapping_path is not None else MappingStore(config.token)
    return RedactionEngine(config, mapping, allocate_tokens=allocate)


@pytest.mark.parametrize("suffix", [".doc", ".wps"])
def test_legacy_word_is_converted_then_strictly_redacted(suffix: str, rules_path: Path, tmp_path: Path) -> None:
    src = tmp_path / f"旧版内文{suffix}"
    _create_wps_legacy(
        src,
        "清风文化长廊建设项目检查通知\r综合办公室 张晓明\r联系电话：13800138000\r检查日期：2026年12月26日\r预算金额：12345.67元",
    )
    assert src.is_file() and src.read_bytes()[:4] == b"\xd0\xcf\x11\xe0"
    original_bytes = src.read_bytes()
    expected = {"项目名称": 1, "内设机构": 1, "姓名": 1, "手机号": 1, "日期": 1, "金额": 1}

    scanner = _engine(rules_path, allocate=False)
    scan_outcome = scan_path(src, scanner)
    assert dict(scan_outcome.counts) == expected
    assert any("WPS Writer" in warning for warning in scan_outcome.warnings)
    assert scanner.mapping.entries == []

    mapping_path = tmp_path / "map" / "mapping.json"
    engine = _engine(rules_path, mapping_path)
    out = tmp_path / "out" / f"旧版内文{suffix}.docx"  # CLI 会把旧版输入输出名改为 .docx
    outcome = redact_path(src, out, engine)
    engine.mapping.save()
    assert src.read_bytes() == original_bytes
    assert dict(outcome.counts) == expected
    assert any("WPS Writer" in warning for warning in outcome.warnings)
    assert any("严格模式" in warning for warning in outcome.warnings)
    assert out.is_file()
    text = "\n".join(p.text for p in Document(out).paragraphs)
    assert "【项目名称_001】检查通知" in text
    assert "【内设机构_001】 【姓名_001】" in text
    assert "联系电话：【手机号_001】" in text
    assert "检查日期：【日期_001】" in text
    assert "预算金额：【金额_001】" in text
    for sensitive in ["13800138000", "2026年12月26日", "12345.67", "张晓明", "综合办公室", "清风文化长廊建设项目"]:
        assert sensitive not in text
    # 输出是纯文字 DOCX，可还原文字；不包含任何嵌入对象
    restorer = _engine(rules_path, mapping_path, allocate=False)
    restored_path = tmp_path / "restored" / "旧版还原.docx"
    restore_path(out, restored_path, restorer)
    restored_text = "\n".join(p.text for p in Document(restored_path).paragraphs)
    for original in ["清风文化长廊建设项目", "综合办公室", "张晓明", "13800138000", "2026年12月26日", "12345.67"]:
        assert original in restored_text

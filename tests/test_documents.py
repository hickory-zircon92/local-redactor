from __future__ import annotations

import io
import zipfile
from collections import Counter
from pathlib import Path

import openpyxl
import pymupdf
import pytest
from docx import Document
from openpyxl.comments import Comment
from PIL import Image, ImageDraw
from pptx import Presentation
from pptx.util import Inches

from redactor.processors import ProcessingError, UnsupportedFormatError, redact_path, restore_path, scan_path
from redactor.processors.ooxml import _transform_word
from redactor.validators import id_card_check_digit, uscc_check_digit

PHONE = "13800138000"
EMAIL = "zhang.san@example.com"
CARD = "4111111111111111"
ID = "11010519491231002X"
USCC = "91350100M000100Y4" + uscc_check_digit("91350100M000100Y4")
PROJECT = "清风文化长廊建设项目"
ORG = "青松建设有限公司"
ORG2 = "南山监理有限公司"
PERSON = "张晓明"
CUSTOM = "HT-2026-001"


# --------------------------------------------------------------------------- DOCX
def _make_docx(path: Path) -> dict[str, str]:
    doc = Document()
    doc.core_properties.author = "原始作者甲"
    doc.core_properties.last_modified_by = "修改人乙"
    doc.core_properties.title = "敏感标题"
    doc.core_properties.subject = "敏感主题"
    doc.core_properties.comments = "敏感备注"
    doc.core_properties.keywords = "关键词一,关键词二"
    doc.core_properties.category = "内部合同"
    p = doc.add_paragraph()
    p.add_run("联系人电话：").bold = True
    run = p.add_run("138")
    run.bold = True
    p.add_run("0013")
    p.add_run("8000")
    p2 = doc.add_paragraph(f"邮箱 {EMAIL}，银行卡 {CARD}。")
    doc.add_paragraph("普通文字保持不变，金额 12345.67 元。")
    table = doc.add_table(rows=1, cols=3)
    table.cell(0, 0).text = f"项目：{PROJECT}"
    table.cell(0, 1).text = f"姓名：{PERSON}"
    table.cell(0, 2).text = f"身份证：{ID}"
    section = doc.sections[0]
    section.header.paragraphs[0].text = f"编制单位：{ORG}"
    section.footer.paragraphs[0].text = f"监理单位：{ORG2}，统一社会信用代码 {USCC}"
    doc.save(path)
    return {
        "main": p.text,
        "main2": p2.text,
        "table0": table.cell(0, 0).text,
        "header": section.header.paragraphs[0].text,
        "footer": section.footer.paragraphs[0].text,
    }


def _docx_visible_text(path: Path) -> list[str]:
    doc = Document(path)
    texts: list[str] = []
    for p in doc.paragraphs:
        texts.append(p.text)
    for table in doc.tables:
        for row in table.rows:
            for cell in row.cells:
                texts.append(cell.text)
    for section in doc.sections:
        for container in (section.header, section.footer):
            texts.extend(p.text for p in container.paragraphs)
    return texts


def test_docx_redact_scan_restore(engine_factory, tmp_path: Path) -> None:
    src = tmp_path / "合同.docx"
    original = _make_docx(src)
    original_bytes = src.read_bytes()
    mapping_path = tmp_path / "map" / "mapping.json"

    scanner = engine_factory(allocate=False)
    scan_outcome = scan_path(src, scanner)
    expected = Counter({"手机号": 1, "邮箱": 1, "银行卡号": 1, "项目名称": 1, "姓名": 1, "身份证号": 1, "单位名称": 2, "统一社会信用代码": 1})
    assert scan_outcome.counts == expected
    assert scanner.mapping.entries == []

    engine = engine_factory(mapping_path)
    out = tmp_path / "out" / "合同.docx"
    outcome = redact_path(src, out, engine)
    assert outcome.counts == expected
    engine.mapping.save()

    assert src.read_bytes() == original_bytes  # 原文件不变
    texts = _docx_visible_text(out)
    joined = "\n".join(texts)
    assert "联系人电话：【手机号_001】" in joined
    assert "邮箱 【邮箱_001】，银行卡 【银行卡号_001】。" in joined
    assert "普通文字保持不变，金额 12345.67 元。" in joined
    assert "项目：【项目名称_001】" in joined
    assert "姓名：【姓名_001】" in joined
    assert "身份证：【身份证号_001】" in joined
    assert "编制单位：【单位名称_001】" in joined
    assert f"监理单位：【单位名称_002】，统一社会信用代码 【统一社会信用代码_001】" in joined
    for sensitive in [PHONE, EMAIL, CARD, ID, PROJECT, ORG, ORG2, PERSON, USCC]:
        assert sensitive not in joined
    # 跨 run 的号码被放回起始 run，粗体格式仍保留
    redacted_doc = Document(out)
    runs = redacted_doc.paragraphs[0].runs
    assert runs[0].text == "联系人电话："
    assert runs[1].text == "【手机号_001】"
    assert runs[1].bold is True
    assert all(not (run.text or "") for run in runs[2:])

    props = redacted_doc.core_properties
    for value in (props.author, props.last_modified_by, props.title, props.subject, props.comments, props.keywords, props.category):
        assert not value

    # 还原
    restorer = engine_factory(mapping_path)
    restored = tmp_path / "restored.docx"
    restored_outcome = restore_path(out, restored, restorer)
    assert sum(restored_outcome.counts.values()) == 9
    assert restored_outcome.counts == Counter({"手机号": 1, "邮箱": 1, "银行卡号": 1, "项目名称": 1, "姓名": 1, "身份证号": 1, "单位名称": 2, "统一社会信用代码": 1})
    assert _docx_visible_text(restored)[:3] == [original["main"], original["main2"], "普通文字保持不变，金额 12345.67 元。"]
    restored_text = "\n".join(_docx_visible_text(restored))
    for value in original.values():
        assert value in restored_text
    # 元数据属于一次性清除，不在正文映射中，还原后不会恢复敏感作者信息
    assert not Document(restored).core_properties.author


def test_docx_transform_handles_deleted_text_and_authors(engine_factory) -> None:
    engine = engine_factory()
    xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        "<w:body><w:p><w:r><w:t>电话 138</w:t></w:r><w:r><w:delText>00138000</w:delText></w:r></w:p>"
        '<w:comment w:id="1" w:author="原作者丙" w:initials="YZ">'
        "<w:p><w:r><w:t>由李芳提供</w:t></w:r></w:p></w:comment></w:body></w:document>"
    ).encode("utf-8")
    counts: Counter[str] = Counter()
    output = _transform_word(xml, engine, counts, scrub=True, mode="redact").decode("utf-8")
    assert counts == Counter({"手机号": 1, "姓名": 1})
    assert "【手机号_001】" in output
    assert "【姓名_001】" in output
    assert "00138000" not in output
    assert "原作者丙" not in output and "YZ" not in output
    assert "已脱敏" in output


# --------------------------------------------------------------------------- XLSX
def _make_xlsx(path: Path) -> None:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "主表"
    ws["A1"] = "联系电话"
    ws["B1"] = int(PHONE)  # 数值型手机号
    ws["A2"] = "姓名"
    ws["B2"] = PERSON
    ws["A3"] = "邮箱"
    ws["B3"] = EMAIL
    ws["C1"] = "=SUM(1,2)"
    ws["C2"] = "普通文本"
    ws["B2"].comment = Comment(f"由{PERSON}提供，电话{PHONE}", "原作者丁")
    ws.oddFooter.center.text = f"联系人邮箱：{EMAIL}"
    hidden = wb.create_sheet("隐藏页")
    hidden.sheet_state = "hidden"
    hidden["A1"] = f"证件号：{ID}"
    hidden["A2"] = 4001234567  # 看起来像号码但不在规则范围，应原样保留
    wb.properties.creator = "原作者丁"
    wb.properties.lastModifiedBy = "修改人戊"
    wb.properties.title = "敏感标题"
    wb.properties.subject = "敏感主题"
    wb.properties.description = "敏感说明"
    wb.properties.keywords = "关键词"
    wb.properties.category = "内部资料"
    wb.save(path)


def test_xlsx_redact_scan_restore(engine_factory, tmp_path: Path) -> None:
    src = tmp_path / "台账.xlsx"
    _make_xlsx(src)
    original_bytes = src.read_bytes()
    mapping_path = tmp_path / "map" / "mapping.json"

    scanner = engine_factory(allocate=False)
    scan_outcome = scan_path(src, scanner)
    expected = Counter({"手机号": 2, "姓名": 2, "邮箱": 2, "身份证号": 1})
    assert scan_outcome.counts == expected
    assert scanner.mapping.entries == []

    engine = engine_factory(mapping_path)
    out = tmp_path / "out" / "台账.xlsx"
    outcome = redact_path(src, out, engine)
    assert outcome.counts == expected
    engine.mapping.save()
    assert src.read_bytes() == original_bytes

    wb = openpyxl.load_workbook(out, data_only=False)
    ws = wb["主表"]
    assert ws["B1"].value == "【手机号_001】"
    assert ws["B2"].value == "【姓名_001】"
    assert ws["B3"].value == "【邮箱_001】"
    assert ws["C1"].value == "=SUM(1,2)" and ws["C1"].data_type == "f"
    assert ws["C2"].value == "普通文本"
    assert ws["B2"].comment is not None
    assert ws["B2"].comment.text == "由【姓名_001】提供，电话【手机号_001】"
    assert ws["B2"].comment.author == "已脱敏"
    assert ws.oddFooter.center.text == "联系人邮箱：【邮箱_001】"
    hidden = wb["隐藏页"]
    assert hidden.sheet_state == "hidden"
    assert hidden["A1"].value == "证件号：【身份证号_001】"
    assert hidden["A2"].value == 4001234567
    for attr in ("creator", "lastModifiedBy", "title", "subject", "description", "keywords", "category"):
        assert not getattr(wb.properties, attr)
    wb.close()

    # 原始 XML 中不应再残留敏感原文
    with zipfile.ZipFile(out) as zf:
        package_text = "\n".join(zf.read(name).decode("utf-8", errors="ignore") for name in zf.namelist() if name.endswith(".xml"))
    for sensitive in [PHONE, EMAIL, ID, PERSON, "原作者丁", "修改人戊", "敏感说明"]:
        assert sensitive not in package_text

    restorer = engine_factory(mapping_path)
    restored = tmp_path / "restored.xlsx"
    restored_outcome = restore_path(out, restored, restorer)
    assert restored_outcome.counts == expected
    wb2 = openpyxl.load_workbook(restored, data_only=False)
    ws2 = wb2["主表"]
    assert ws2["B1"].value == PHONE  # 数值单元格还原为等值文本
    assert ws2["B2"].value == PERSON
    assert ws2["B3"].value == EMAIL
    assert ws2["C1"].value == "=SUM(1,2)"
    assert ws2["B2"].comment.text == f"由{PERSON}提供，电话{PHONE}"
    assert ws2.oddFooter.center.text == f"联系人邮箱：{EMAIL}"
    assert wb2["隐藏页"]["A1"].value == f"证件号：{ID}"
    wb2.close()


# --------------------------------------------------------------------------- PPTX
def _make_pptx(path: Path) -> dict[str, str]:
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[1])
    slide.shapes.title.text = f"{PROJECT}汇报"
    body = slide.placeholders[1]
    body.text = f"汇报人：{PERSON}  电话：{PHONE}"
    rows, cols = 1, 2
    table = slide.shapes.add_table(rows, cols, Inches(1), Inches(4), Inches(6), Inches(1)).table
    table.cell(0, 0).text = ORG
    table.cell(0, 1).text = EMAIL
    notes = slide.notes_slide.notes_text_frame
    notes.text = f"备注：{CUSTOM}，银行卡 {CARD}"
    prs.core_properties.author = "原作者己"
    prs.core_properties.last_modified_by = "修改人庚"
    prs.core_properties.title = "敏感标题"
    prs.core_properties.subject = "敏感主题"
    prs.core_properties.comments = "敏感备注"
    prs.core_properties.keywords = "关键词"
    prs.core_properties.category = "内部汇报"
    prs.save(path)
    return {"title": slide.shapes.title.text, "body": body.text, "cell0": table.cell(0, 0).text, "cell1": table.cell(0, 1).text, "notes": notes.text}


def _pptx_visible_text(path: Path) -> list[str]:
    prs = Presentation(path)
    texts: list[str] = []
    for slide in prs.slides:
        for shape in slide.shapes:
            if shape.has_text_frame:
                texts.append(shape.text_frame.text)
            if getattr(shape, "has_table", False) and shape.has_table:
                for row in shape.table.rows:
                    for cell in row.cells:
                        texts.append(cell.text)
        if slide.has_notes_slide:
            texts.append(slide.notes_slide.notes_text_frame.text)
    return texts


def test_pptx_redact_scan_restore(engine_factory, tmp_path: Path) -> None:
    src = tmp_path / "汇报.pptx"
    original = _make_pptx(src)
    original_bytes = src.read_bytes()
    mapping_path = tmp_path / "map" / "mapping.json"

    scanner = engine_factory(allocate=False)
    expected = Counter({"项目名称": 1, "姓名": 1, "手机号": 1, "单位名称": 1, "邮箱": 1, "自定义敏感词": 1, "银行卡号": 1})
    assert scan_path(src, scanner).counts == expected
    assert scanner.mapping.entries == []

    engine = engine_factory(mapping_path)
    out = tmp_path / "out" / "汇报.pptx"
    outcome = redact_path(src, out, engine)
    assert outcome.counts == expected
    engine.mapping.save()
    assert src.read_bytes() == original_bytes

    joined = "\n".join(_pptx_visible_text(out))
    assert f"【项目名称_001】汇报" in joined
    assert "汇报人：【姓名_001】  电话：【手机号_001】" in joined
    assert "【单位名称_001】" in joined
    assert "【邮箱_001】" in joined
    assert "备注：【自定义敏感词_001】，银行卡 【银行卡号_001】" in joined
    for sensitive in [PROJECT, PERSON, PHONE, ORG, EMAIL, CUSTOM, CARD]:
        assert sensitive not in joined
    props = Presentation(out).core_properties
    for value in (props.author, props.last_modified_by, props.title, props.subject, props.comments, props.keywords, props.category):
        assert not value
    with zipfile.ZipFile(out) as zf:
        assert not any(name.lower().startswith("docprops/thumbnail.") for name in zf.namelist())
        rels = zf.read("_rels/.rels").decode("utf-8")
        assert "thumbnail" not in rels.lower()
        xml_text = "\n".join(zf.read(name).decode("utf-8", errors="ignore") for name in zf.namelist() if name.startswith("ppt/") and name.endswith(".xml"))
    for sensitive in [PROJECT, PERSON, PHONE, ORG, EMAIL, CUSTOM, CARD, "原作者己"]:
        assert sensitive not in xml_text

    restorer = engine_factory(mapping_path)
    restored = tmp_path / "restored.pptx"
    restored_outcome = restore_path(out, restored, restorer)
    assert restored_outcome.counts == expected
    texts = _pptx_visible_text(restored)
    for value in original.values():
        assert value in texts


# --------------------------------------------------------------------------- PDF
def _make_text_pdf(path: Path) -> None:
    org_en = "ACME Testing Ltd"
    doc = pymupdf.open()
    page = doc.new_page(width=480, height=260)
    page.insert_text((40, 60), f"Company: {org_en}", fontsize=12)
    page.insert_text((40, 90), f"Phone: {PHONE}", fontsize=12)
    page.insert_text((40, 120), f"Email: {EMAIL}", fontsize=12)
    page.insert_text((40, 150), f"Card: {CARD}", fontsize=12)
    page.insert_text((40, 180), f"USCC: {USCC}", fontsize=12)
    doc.set_metadata({"author": "Original Author", "title": "Original Title", "subject": "Sensitive subject", "keywords": "secret", "creator": "original-creator"})
    doc.embfile_add("secret-attachment.txt", b"attachment body phone 13800138000")
    doc.save(path)
    doc.close()


def test_pdf_text_layer_redaction_is_irreversible_and_verified(engine_factory, tmp_path: Path) -> None:
    src = tmp_path / "来源.pdf"
    _make_text_pdf(src)
    original_bytes = src.read_bytes()
    engine = engine_factory()
    scan_outcome = scan_path(src, engine)
    expected = Counter({"单位名称": 1, "手机号": 1, "邮箱": 1, "银行卡号": 1, "统一社会信用代码": 1})
    assert scan_outcome.counts == expected
    assert any("不可逆" in w for w in scan_outcome.warnings)
    assert engine.mapping.entries == []

    out = tmp_path / "out" / "来源.pdf"
    outcome = redact_path(src, out, engine)
    assert outcome.counts == expected
    assert engine.mapping.entries == []  # PDF 不生成占位符
    assert any("不可逆" in w for w in outcome.warnings)
    assert any("已移除 1 个 PDF 嵌入附件" in w for w in outcome.warnings)
    assert src.read_bytes() == original_bytes

    redacted = pymupdf.open(out)
    page = redacted[0]
    text = page.get_text("text")
    for sensitive in ["ACME Testing Ltd", PHONE, EMAIL, CARD, USCC]:
        assert sensitive not in text
    assert "Company:" in text and "Phone:" in text  # 非敏感上下文保留
    meta = redacted.metadata
    for key in ("author", "title", "subject", "keywords", "creator"):
        assert not meta.get(key)
    assert not redacted.embfile_names()
    # 物理遮盖：原手机号区域中心像素应为黑色填充
    rect = page.search_for("Phone:")[0]
    pix = page.get_pixmap(dpi=144)
    scale = 144 / 72
    x = int((rect.x1 + 4) * scale)
    y = int(((rect.y0 + rect.y1) / 2) * scale)
    r, g, b = pix.pixel(x, y)[:3]
    assert r < 80 and g < 80 and b < 80
    redacted.close()
    with pytest.raises(UnsupportedFormatError):
        restore_path(out, tmp_path / "never.pdf", engine)


def test_pdf_image_only_fails_closed(engine_factory, tmp_path: Path) -> None:
    png = tmp_path / "扫描件.png"
    image = Image.new("RGB", (600, 200), "white")
    draw = ImageDraw.Draw(image)
    draw.text((20, 80), f"Phone {PHONE} Email {EMAIL}", fill="black")
    image.save(png)
    doc = pymupdf.open()
    page = doc.new_page(width=600, height=200)
    page.insert_image(page.rect, filename=str(png))
    src = tmp_path / "扫描件.pdf"
    doc.save(src)
    doc.close()

    engine = engine_factory()
    scan_outcome = scan_path(src, engine)
    assert scan_outcome.counts == Counter()
    assert any("可能是扫描件" in w for w in scan_outcome.warnings)
    out = tmp_path / "out" / "扫描件.pdf"
    with pytest.raises(ProcessingError, match="没有可提取文字层"):
        redact_path(src, out, engine)
    assert not out.exists()
    if out.parent.exists():
        assert list(out.parent.iterdir()) == []

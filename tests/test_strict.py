from __future__ import annotations

import io
import zipfile
from collections import Counter
from pathlib import Path

import openpyxl
import pytest
import pymupdf
from docx import Document
from docx.shared import Inches
from openpyxl.chart import BarChart, Reference
from openpyxl.comments import Comment
from openpyxl.drawing.image import Image as XLImage
from openpyxl.workbook.defined_name import DefinedName
from PIL import Image, ImageDraw, ImageFont
from pptx import Presentation
from pptx.chart.data import ChartData
from pptx.enum.chart import XL_CHART_TYPE
from pptx.util import Inches as PInches

from redactor.config import load_config
from redactor.engine import RedactionEngine
from redactor.mapping import MappingStore
from redactor.ocr import _font_path, ocr_image
from redactor.processors import ProcessingError, UnsupportedFormatError, redact_path, restore_path, scan_path


def _png_bytes(size: tuple[int, int] = (80, 40), color: str = "red") -> bytes:
    image = Image.new("RGB", size, color)
    draw = ImageDraw.Draw(image)
    draw.rectangle((5, 5, size[0] - 6, size[1] - 6), outline="white")
    out = io.BytesIO()
    image.save(out, format="PNG")
    return out.getvalue()


def _strict_engine(rules_path: Path, mapping_path: Path | None = None, *, allocate: bool = True) -> RedactionEngine:
    config = load_config(rules_path.parent / "strict-gov.yaml")
    assert config.strict is True
    mapping = MappingStore(config.token, mapping_path) if mapping_path is not None else MappingStore(config.token)
    return RedactionEngine(config, mapping, allocate_tokens=allocate)


def test_strict_rules_cover_direct_and_indirect_clues(rules_path: Path) -> None:
    engine = _strict_engine(rules_path)
    text = (
        "某政发〔2026〕12号\n"
        "综合办公室 张晓明（分管副局长）联系电话 13800138000，于2026年12月26日"
        "在清风文化长廊建设项目现场检查，地址清风路100号，预算12345.67元，"
        "详见《关于清风文化长廊建设项目的通知》。共3项任务，完成率95.5%。"
    )
    result = engine.process_text(text)
    assert "【文号_001】" in result.text
    assert "【内设机构_001】 【姓名_001】（【职务称呼_001】）" in result.text
    assert "联系电话 【手机号_001】" in result.text
    assert "于【日期_001】在【项目名称_001】现场检查" in result.text
    assert "地址【地址地点_001】" in result.text
    assert "预算【金额_001】" in result.text
    assert "详见【文件名称_001】。" in result.text
    assert "共【数字_001】项任务，完成率【数字_002】%。" in result.text
    for sensitive in [
        "某政发",
        "〔2026〕12号",
        "综合办公室",
        "张晓明",
        "分管副局长",
        "13800138000",
        "2026年12月26日",
        "清风文化长廊建设项目",
        "清风路100号",
        "12345.67",
        "《关于清风文化长廊建设项目的通知》",
    ]:
        assert sensitive not in result.text, sensitive
    assert result.counts == Counter(
        {
            "文号": 1,
            "内设机构": 1,
            "姓名": 1,
            "职务称呼": 1,
            "手机号": 1,
            "日期": 1,
            "项目名称": 1,
            "地址地点": 1,
            "金额": 1,
            "文件名称": 1,
            "数字": 2,
        }
    )


def test_strict_special_forms_and_priority(rules_path: Path) -> None:
    engine = _strict_engine(rules_path)
    text = (
        "2026年12月完成，2026年总结，12月26日召开，二〇二六年十二月二十六日印发。"
        "大写金额人民币壹万贰仟叁佰元整，另有￥5000元、500万元、人民币 3.5 亿元、12345.67 元。"
        "官网 https://www.example.gov.cn/a?x=1 ，内网 192.168.1.10 ，编号 A-2026-009，比例 12.5%。"
        "身份证 11010519491231002X，银行卡 4111111111111111，信用代码 91350100M000100Y43。"
    )
    result = engine.process_text(text)
    # 日期、金额各按出现顺序编号；不得被 any_number 拆成多个数字
    assert result.text.startswith("【日期_001】完成，【日期_002】总结，【日期_003】召开，【日期_004】印发。")
    assert "大写金额人民币【金额_001】，另有【金额_002】、【金额_003】、【金额_004】、【金额_005】。" in result.text
    assert "官网 【网址_001】 ，内网 【IP地址_001】 ，编号 A-【数字_001】-【数字_002】，比例 【数字_003】%。" in result.text
    assert result.text.endswith("身份证 【身份证号_001】，银行卡 【银行卡号_001】，信用代码 【统一社会信用代码_001】。")
    assert "【数字_004】" not in result.text
    assert result.counts["日期"] == 4
    assert result.counts["金额"] == 5
    assert result.counts["网址"] == 1
    assert result.counts["IP地址"] == 1
    assert result.counts["身份证号"] == 1
    assert result.counts["银行卡号"] == 1
    assert result.counts["统一社会信用代码"] == 1
    restored = engine.restore_text(result.text)
    assert restored.text == text


def test_strict_docx_removes_all_visual_payloads_but_keeps_text_styles(rules_path: Path, tmp_path: Path) -> None:
    src = tmp_path / "gov.docx"
    doc = Document()
    doc.core_properties.author = "原始作者甲"
    doc.core_properties.title = "敏感标题"
    title = doc.add_heading("清风文化长廊建设项目检查通知", level=1)
    p = doc.add_paragraph()
    run = p.add_run("综合办公室 张晓明，电话 ")
    run.bold = True
    p.add_run("13800138000")
    p.add_run("，检查日期 2026年12月26日。").italic = True
    # 正文内嵌图片（模拟公章/照片）
    p.add_run().add_picture(io.BytesIO(_png_bytes()), width=Inches(0.6))
    section = doc.sections[0]
    section.header.paragraphs[0].text = "某某单位红头"
    section.header.paragraphs[0].add_run().add_picture(io.BytesIO(_png_bytes((120, 30), "darkred")), width=Inches(0.8))
    table = doc.add_table(rows=1, cols=2)
    table.cell(0, 0).text = "项目名称：清风文化长廊建设项目"
    table.cell(0, 1).text = "预算金额：12345.67元"
    doc.save(src)
    original_bytes = src.read_bytes()
    with zipfile.ZipFile(src) as zf:
        assert any(name.startswith("word/media/") for name in zf.namelist())

    mapping_path = tmp_path / "map" / "mapping.json"
    engine = _strict_engine(rules_path, mapping_path)
    out = tmp_path / "out" / "gov.docx"
    outcome = redact_path(src, out, engine)
    engine.mapping.save()
    assert src.read_bytes() == original_bytes
    assert any("严格模式" in warning for warning in outcome.warnings)
    assert outcome.counts["手机号"] == 1
    assert outcome.counts["日期"] == 1
    assert outcome.counts["项目名称"] == 2  # 标题与表格各一处，同值同码
    assert outcome.counts["金额"] == 1
    # 输出仍是可被 python-docx 正常打开的 DOCX
    redacted = Document(out)
    text = "\n".join([p.text for p in redacted.paragraphs] + [c.text for row in redacted.tables[0].rows for c in row.cells] + [p.text for p in redacted.sections[0].header.paragraphs])
    assert "【项目名称_001】检查通知" in text
    assert "【内设机构_001】 【姓名_001】" in text
    assert "【手机号_001】" in text and "【日期_001】" in text
    assert "预算金额：【金额_001】" in text or "预算金额【金额_001】" in text
    assert "13800138000" not in text and "2026年12月26日" not in text and "12345.67" not in text
    # 粗体/斜体所在的 run 仍保留格式
    runs = redacted.paragraphs[1].runs
    assert runs[0].bold is True and "【内设机构_001】" in runs[0].text
    assert any(r.italic and "【日期_001】" in r.text for r in runs if r.text)
    # 包内不能残留图片字节、媒体目录、缩略图或悬空图片关系
    with zipfile.ZipFile(out) as zf:
        names = zf.namelist()
        assert not any(name.lower().startswith("word/media/") or "/embeddings/" in name.lower() for name in names)
        assert not any(name.lower().startswith("docprops/thumbnail.") for name in names)
        all_xml = "\n".join(zf.read(name).decode("utf-8", errors="ignore") for name in names if name.endswith((".xml", ".rels")))
        assert "<w:drawing" not in all_xml and "<w:pict" not in all_xml
        assert "<pic:pic" not in all_xml
        rels = "\n".join(zf.read(name).decode("utf-8") for name in names if name.endswith(".rels"))
        assert "/relationships/image" not in rels
        assert "word/media" not in rels
        content_types = zf.read("[Content_Types].xml").decode("utf-8")
        assert "/word/media/" not in content_types
        # 原始敏感图片的二进制流不得出现在任何输出条目中
        original_png = _png_bytes()
        assert all(original_png not in zf.read(name) for name in names)
        assert not any(b"PNG" in zf.read(name)[:8] and name.startswith("word/media") for name in names)

    # 纯文字部分可还原；被删除的视觉对象不恢复
    restorer = _strict_engine(rules_path, mapping_path, allocate=False)
    restored_path = tmp_path / "restored" / "gov.docx"
    restore_path(out, restored_path, restorer)
    restored = Document(restored_path)
    restored_text = "\n".join([p.text for p in restored.paragraphs] + [c.text for row in restored.tables[0].rows for c in row.cells])
    assert "清风文化长廊建设项目检查通知" in restored_text
    assert "13800138000" in restored_text and "2026年12月26日" in restored_text and "12345.67元" in restored_text
    with zipfile.ZipFile(restored_path) as zf:
        assert not any(name.startswith("word/media/") for name in zf.namelist())


def test_strict_pptx_removes_pictures_charts_and_objects(rules_path: Path, tmp_path: Path) -> None:
    src = tmp_path / "gov.pptx"
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[1])
    slide.shapes.title.text = "清风文化长廊建设项目汇报"
    body = slide.placeholders[1]
    body.text = "综合办公室 张晓明\n联系电话：13800138000\n日期：2026年12月26日"
    # 保留的表格（有文字，应保留）
    table = slide.shapes.add_table(1, 2, PInches(0.8), PInches(4.0), PInches(6), PInches(0.8)).table
    table.cell(0, 0).text = "预算金额"
    table.cell(0, 1).text = "12345.67元"
    # 图片（Logo/公章）与图表（嵌入数据）都应被移除
    slide.shapes.add_picture(io.BytesIO(_png_bytes()), PInches(6.4), PInches(0.4), width=PInches(1.0))
    chart_data = ChartData()
    chart_data.categories = ["一季度", "二季度"]
    chart_data.add_series("内部预算", (100.0, 200.0))
    slide.shapes.add_chart(XL_CHART_TYPE.COLUMN_CLUSTERED, PInches(0.8), PInches(5.0), PInches(3.0), PInches(2.0), chart_data)
    prs.core_properties.author = "原始作者甲"
    prs.core_properties.title = "敏感标题"
    prs.save(src)
    original_bytes = src.read_bytes()
    with zipfile.ZipFile(src) as zf:
        names = zf.namelist()
        assert any(name.startswith("ppt/media/") for name in names)
        assert any(name.startswith("ppt/charts/") for name in names)

    mapping_path = tmp_path / "map" / "mapping.json"
    engine = _strict_engine(rules_path, mapping_path)
    out = tmp_path / "out" / "gov.pptx"
    outcome = redact_path(src, out, engine)
    engine.mapping.save()
    assert src.read_bytes() == original_bytes
    assert any("严格模式" in warning for warning in outcome.warnings)
    # 仍是可打开的 PPTX，而且只剩文字形状与表格
    redacted = Presentation(out)
    assert len(redacted.slides) == 1
    slide_out = redacted.slides[0]
    assert slide_out.shapes.title.text == "【项目名称_001】汇报"
    texts = []
    for shape in slide_out.shapes:
        if shape.has_text_frame:
            texts.append(shape.text_frame.text)
        if getattr(shape, "has_table", False) and shape.has_table:
            texts.extend(cell.text for row in shape.table.rows for cell in row.cells)
        assert shape.shape_type not in (13, 3)  # PICTURE / CHART 不应存在
    joined = "\n".join(texts)
    assert "联系电话：【手机号_001】" in joined and "日期：【日期_001】" in joined
    assert "预算金额" in joined and "【金额_001】" in joined
    assert "13800138000" not in joined and "2026年12月26日" not in joined and "12345.67" not in joined
    for value in (redacted.core_properties.author, redacted.core_properties.title):
        assert not value
    with zipfile.ZipFile(out) as zf:
        names = zf.namelist()
        assert not any(name.startswith(("ppt/media/", "ppt/charts/", "ppt/embeddings/", "docProps/thumbnail.")) for name in names)
        xml = "\n".join(zf.read(name).decode("utf-8", errors="ignore") for name in names if name.endswith((".xml", ".rels")))
        assert "<p:pic" not in xml and "<a:blip" not in xml and "内部预算" not in xml
        rels = "\n".join(zf.read(name).decode("utf-8") for name in names if name.endswith(".rels"))
        assert "/relationships/image" not in rels and "/relationships/chart" not in rels
        assert "ppt/media" not in rels and "ppt/charts" not in rels
        assert all(_png_bytes() not in zf.read(name) for name in names)

    restorer = _strict_engine(rules_path, mapping_path, allocate=False)
    restored_path = tmp_path / "restored" / "gov.pptx"
    restore_path(out, restored_path, restorer)
    restored = Presentation(restored_path)
    restored_text = "\n".join(
        [shape.text_frame.text for shape in restored.slides[0].shapes if shape.has_text_frame]
        + [cell.text for shape in restored.slides[0].shapes if getattr(shape, "has_table", False) and shape.has_table for row in shape.table.rows for cell in row.cells]
    )
    assert "清风文化长廊建设项目汇报" in restored_text
    assert "联系电话：13800138000" in restored_text and "2026年12月26日" in restored_text
    with zipfile.ZipFile(restored_path) as zf:
        assert not any(name.startswith("ppt/media/") or name.startswith("ppt/charts/") for name in zf.namelist())


def test_strict_xlsx_removes_macros_images_charts_hyperlinks_and_tokenizes_formulas(rules_path: Path, tmp_path: Path) -> None:
    src = tmp_path / "gov.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "主表"
    ws["A1"] = "姓名"
    ws["B1"] = "张晓明"
    ws["A2"] = "手机号"
    ws["B2"] = int("13800138000")
    ws["A3"] = "完成率"
    ws["B3"] = 95.5
    ws["A4"] = "预算说明"
    ws["B4"] = '=CONCAT("张晓明","13800138000")'
    ws["A5"] = "工作链接"
    ws["B5"] = "点击查看"
    ws["B5"].hyperlink = "https://www.example.gov.cn/secret/path?unit=内部"
    ws["B1"].comment = Comment("由张晓明提供 2026年12月26日", "原作者")
    ws.add_image(XLImage(io.BytesIO(_png_bytes((60, 30), "red"))), "D2")
    chart = BarChart()
    chart.add_data(Reference(ws, min_col=2, min_row=4), titles_from_data=False)
    ws.add_chart(chart, "F2")
    wb.defined_names.add(DefinedName("单位内部区域", attr_text="'主表'!$B$1"))
    wb.properties.creator = "原作者"
    wb.properties.title = "敏感标题"
    wb.save(src)
    original_bytes = src.read_bytes()
    with zipfile.ZipFile(src) as zf:
        names = zf.namelist()
        assert any(name.startswith("xl/media/") for name in names)
        assert any(name.startswith("xl/charts/") for name in names)

    mapping_path = tmp_path / "map" / "mapping.json"
    engine = _strict_engine(rules_path, mapping_path)
    out = tmp_path / "out" / "gov.xlsx"
    outcome = redact_path(src, out, engine)
    engine.mapping.save()
    assert src.read_bytes() == original_bytes
    assert any("严格模式" in warning for warning in outcome.warnings)
    assert outcome.counts["姓名"] == 2  # 单元格正文 + 批注
    assert outcome.counts["手机号"] == 1
    assert outcome.counts["数字"] == 1  # 小数 95.5 也代号化
    assert outcome.counts["日期"] == 1  # 批注中的日期
    assert outcome.counts["公式"] == 1
    wb_out = openpyxl.load_workbook(out, data_only=False)
    ws_out = wb_out["主表"]
    assert ws_out["B1"].value == "【姓名_001】"
    assert ws_out["B2"].value == "【手机号_001】"
    assert ws_out["B3"].value.startswith("【数字_")
    assert str(ws_out["B4"].value).startswith("【公式_")
    assert ws_out["B5"].value == "点击查看"
    assert ws_out["B5"].hyperlink is None
    assert not getattr(ws_out, "_images", [])
    assert not getattr(ws_out, "_charts", [])
    assert not getattr(ws_out, "_hyperlinks", [])
    assert ws_out["B1"].comment.text == "由【姓名_001】提供 【日期_001】"
    assert ws_out["B1"].comment.author == "已脱敏"
    assert list(wb_out.defined_names.keys()) == []
    assert not wb_out.properties.creator and not wb_out.properties.title
    wb_out.close()
    with zipfile.ZipFile(out) as zf:
        names = zf.namelist()
        # 批注自带的 VML 注释形状不是图片/图表载体；真正的 drawing、media、charts 必须已消失
        assert not any(name.startswith(("xl/media/", "xl/charts/", "xl/embeddings/", "xl/drawings/drawing")) for name in names)
        package = "\n".join(zf.read(name).decode("utf-8", errors="ignore") for name in names if name.endswith((".xml", ".rels")))
        assert "www.example.gov.cn" not in package
        assert "CONCAT" not in package and "13800138000" not in package and "单位内部区域" not in package
        assert all(_png_bytes((60, 30), "red") not in zf.read(name) for name in names)

    # 公式与文字可以还原；被移除的图片、图表、超链接不会回来
    restorer = _strict_engine(rules_path, mapping_path, allocate=False)
    restored_path = tmp_path / "restored" / "gov.xlsx"
    restore_path(out, restored_path, restorer)
    wb2 = openpyxl.load_workbook(restored_path, data_only=False)
    ws2 = wb2["主表"]
    assert ws2["B1"].value == "张晓明"
    assert ws2["B2"].value == "13800138000"  # 数值还原为等值文本
    assert ws2["B3"].value == "95.5"
    assert str(ws2["B4"].value) == '=CONCAT("张晓明","13800138000")'
    assert ws2["B5"].hyperlink is None
    wb2.close()


# --------------------------------------------------------------------------- 严格 PDF
def test_strict_text_pdf_redacts_text_and_removes_all_raster_images(rules_path: Path, tmp_path: Path) -> None:
    src = tmp_path / "digital.pdf"
    doc = pymupdf.open()
    page = doc.new_page(width=520, height=300)
    page.insert_text((40, 70), "Company: ACME Testing Ltd", fontsize=13)
    page.insert_text((40, 105), "Phone: 13800138000", fontsize=13)
    page.insert_text((40, 140), "Email: zhang.san@example.com", fontsize=13)
    page.insert_text((40, 175), "This ordinary sentence remains.", fontsize=13)
    # 红色图片 Logo（应被严格模式清除）
    page.insert_image(pymupdf.Rect(360, 30, 480, 90), stream=_png_bytes((120, 60), "red"))
    image_rect = pymupdf.Rect(page.get_image_info()[0]["bbox"])
    doc.set_metadata({"author": "Original Author", "title": "Secret Title"})
    doc.save(src)
    doc.close()
    original_bytes = src.read_bytes()

    mapping_path = tmp_path / "map" / "mapping.json"
    engine = _strict_engine(rules_path, mapping_path)
    out = tmp_path / "out" / "digital.pdf"
    outcome = redact_path(src, out, engine)
    assert src.read_bytes() == original_bytes
    assert outcome.counts["单位名称"] == 1
    assert outcome.counts["手机号"] == 1
    assert outcome.counts["邮箱"] == 1
    assert any("严格 PDF 模式" in warning for warning in outcome.warnings)
    assert any("移除/遮盖" in warning for warning in outcome.warnings)
    redacted = pymupdf.open(out)
    assert redacted.page_count == 1
    page_out = redacted[0]
    text = page_out.get_text("text")
    assert "Phone:" in text and "Email:" in text and "This ordinary sentence remains." in text
    for sensitive in ["ACME Testing Ltd", "13800138000", "zhang.san@example.com"]:
        assert sensitive not in text
    assert not page_out.get_images(full=True)  # 全部位图已移除
    for key in ("author", "title", "subject", "keywords", "creator"):
        assert not redacted.metadata.get(key)
    # Logo 区域现在是干净的白色页面背景（不再是红色图片）
    scale = 2.0
    pix = page_out.get_pixmap(dpi=144)
    cx = int((image_rect.x0 + image_rect.x1) / 2 * scale)
    cy = int((image_rect.y0 + image_rect.y1) / 2 * scale)
    r, g, b = pix.pixel(cx, cy)[:3]
    assert min(r, g, b) > 235
    redacted.close()
    with pytest.raises(UnsupportedFormatError):
        restore_path(out, tmp_path / "never.pdf", _strict_engine(rules_path, mapping_path, allocate=False))


def _scan_image() -> Image.Image:
    image = Image.new("RGB", (1200, 380), (255, 250, 245))
    draw = ImageDraw.Draw(image)
    font = ImageFont.truetype(_font_path(), 38)
    draw.text((60, 35), "清风文化长廊建设项目", font=font, fill=(180, 20, 20))
    draw.text((60, 105), "综合办公室  张晓明", font=font, fill=(20, 20, 20))
    draw.text((60, 175), "联系电话：13800138000", font=font, fill=(20, 20, 20))
    draw.text((60, 245), "检查日期：2026年12月26日", font=font, fill=(20, 20, 20))
    draw.text((60, 310), "预算金额：12345.67元", font=font, fill=(20, 20, 20))
    # 模拟红色印章/图形（像素内容，无对应文字规则）
    draw.ellipse((960, 130, 1150, 320), outline=(210, 30, 30), width=8)
    draw.line((980, 220, 1130, 230), fill=(210, 30, 30), width=6)
    return image


def _ocr_text(image: Image.Image) -> str:
    return "".join("".join(box.text for box in ocr_image(image)) for _ in [0])


def test_strict_photo_or_screenshot_is_rebuilt_from_ocr_without_original_pixels(rules_path: Path, tmp_path: Path) -> None:
    src = tmp_path / "scan.png"
    original = _scan_image()
    original.save(src)
    original_bytes = src.read_bytes()
    mapping_path = tmp_path / "map" / "mapping.json"
    engine = _strict_engine(rules_path, mapping_path)
    out = tmp_path / "out" / "scan.png"
    outcome = redact_path(src, out, engine)
    engine.mapping.save()
    assert src.read_bytes() == original_bytes
    assert any("OCR 重建模式" in warning for warning in outcome.warnings)
    assert outcome.counts["项目名称"] == 1
    assert outcome.counts["内设机构"] == 1
    assert outcome.counts["姓名"] == 1
    assert outcome.counts["手机号"] == 1
    assert outcome.counts["日期"] == 1
    assert outcome.counts["金额"] == 1
    assert len(engine.mapping.entries) == 6
    with Image.open(out) as redacted:
        rgb = redacted.convert("RGB")
        assert rgb.size == original.size
        # 原始图有彩色印章/红头；重建图只有白底黑字，所有像素 R=G=B
        extrema = rgb.getextrema()
        assert all(channel == extrema[0] for channel in extrema)  # R/G/B 三通道取值范围完全一致
        picture = rgb.copy()
    rebuilt_text = _ocr_text(picture)
    for sensitive in ["清风文化长廊建设项目", "综合办公室", "张晓明", "13800138000", "2026年12月26日", "12345.67"]:
        assert sensitive not in rebuilt_text, sensitive
    assert "001" in rebuilt_text  # 重建稿中应有类型化占位符
    # 原图含有彩色像素，重建图不含任何彩色像素（印章/红头已随原始像素一并丢弃）
    orig_pixels = original.convert("RGB").get_flattened_data()
    assert any(not (r == g == b) for r, g, b in orig_pixels)
    with pytest.raises(UnsupportedFormatError):
        restore_path(out, tmp_path / "restored.png", _strict_engine(rules_path, mapping_path, allocate=False))


def test_strict_scanned_pdf_page_is_ocr_rebuilt_and_original_pixels_removed(rules_path: Path, tmp_path: Path) -> None:
    src = tmp_path / "scanned.pdf"
    original = _scan_image()
    png = io.BytesIO()
    original.save(png, format="PNG")
    doc = pymupdf.open()
    page = doc.new_page(width=600, height=190)
    page.insert_image(page.rect, stream=png.getvalue())
    doc.set_metadata({"author": "扫描仪作者", "title": "内部文件", "creator": "scanner-app"})
    doc.save(src)
    doc.close()
    original_bytes = src.read_bytes()
    mapping_path = tmp_path / "map" / "mapping.json"
    engine = _strict_engine(rules_path, mapping_path)
    out = tmp_path / "out" / "scanned.pdf"
    outcome = redact_path(src, out, engine)
    engine.mapping.save()
    assert src.read_bytes() == original_bytes
    assert any("严格 PDF 模式" in warning for warning in outcome.warnings)
    assert any("OCR 重建" in warning or "OCR重建" in warning.replace(" ", "") for warning in outcome.warnings)
    assert outcome.counts["项目名称"] == 1
    assert outcome.counts["内设机构"] == 1
    assert outcome.counts["姓名"] == 1
    assert outcome.counts["手机号"] == 1
    assert outcome.counts["日期"] == 1
    assert outcome.counts["金额"] == 1
    redacted = pymupdf.open(out)
    try:
        assert redacted.page_count == 1
        assert not redacted[0].get_text("text").strip()  # 重建页为纯图像OCR版，无原始隐藏文字层
        for key in ("author", "title", "creator"):
            assert not redacted.metadata.get(key)
        images = redacted[0].get_images(full=True)
        assert len(images) == 1  # 只有重绘后的洁净图像
        xref = images[0][0]
        extracted = redacted.extract_image(xref)["image"]
        assert extracted != png.getvalue()
        with Image.open(io.BytesIO(extracted)) as rebuilt:
            rgb = rebuilt.convert("RGB")
            extrema = rgb.getextrema()
            assert all(channel == extrema[0] for channel in extrema)  # 只含灰度白底黑字，无红章像素
            rebuilt_text = _ocr_text(rgb.copy())
        for sensitive in ["清风文化长廊建设项目", "综合办公室", "张晓明", "13800138000", "2026年12月26日", "12345.67"]:
            assert sensitive not in rebuilt_text, sensitive
        assert "001" in rebuilt_text
    finally:
        redacted.close()

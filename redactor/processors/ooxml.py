"""DOCX / PPTX：直接编辑 OOXML 包中的文本节点，保留样式与未改动部件。"""

from __future__ import annotations

import re
import zipfile
from collections import Counter
from pathlib import Path

from lxml import etree

from ..engine import apply_replacements_to_nodes
from .common import FileOutcome, ProcessingError, atomic_output

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
A_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"
P_NS = "http://schemas.openxmlformats.org/presentationml/2006/main"
R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
W = f"{{{W_NS}}}"
A = f"{{{A_NS}}}"
P = f"{{{P_NS}}}"
DC_NS = "http://purl.org/dc/elements/1.1/"
CP_NS = "http://schemas.openxmlformats.org/package/2006/metadata/core-properties"
EP_NS = "http://schemas.openxmlformats.org/officeDocument/2006/extended-properties"
REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"

CORE_CLEAR_TAGS = {
    f"{{{DC_NS}}}creator",
    f"{{{DC_NS}}}description",
    f"{{{DC_NS}}}title",
    f"{{{DC_NS}}}subject",
    f"{{{CP_NS}}}lastModifiedBy",
    f"{{{CP_NS}}}keywords",
    f"{{{CP_NS}}}category",
    f"{{{CP_NS}}}contentStatus",
}
APP_CLEAR_TAGS = {
    f"{{{EP_NS}}}Company",
    f"{{{EP_NS}}}Manager",
    f"{{{EP_NS}}}HyperlinkBase",
    f"{{{EP_NS}}}Template",
}
REDACTED_AUTHOR = "已脱敏"

# 严格模式：这些部件属于图片、嵌入对象、宏、图表、图示或自定义 XML，整体不写入输出。
_STRICT_DROP_PART = re.compile(
    r"^(?:word|ppt)/(?:media|embeddings|charts|diagrams|activeX|drawings?|customXml)/|"
    r"^(?:customXml)/|"
    r"(?:^|/)vbaproject\.bin$|"
    r"(?:^|/)activeX[^/]*\.bin$",
    re.IGNORECASE,
)
_STRICT_DROP_REL_TYPES = {
    "image",
    "chart",
    "chartUserShapes",
    "chartStyle",
    "chartColorStyle",
    "oleObject",
    "package",
    "video",
    "audio",
    "media",
    "hyperlink",
    "vmlDrawing",
    "diagramData",
    "diagramDrawing",
    "diagramLayout",
    "diagramQuickStyle",
    "diagramColors",
    "activeXControlBinary",
    "control",
    "customXml",
    "customXmlProps",
}
_STRICT_VISUAL_MARKERS = (
    b"<w:drawing",
    b"<w:pict",
    b"<w:object",
    b"<p:pic",
    b"<a:blip",
    b"<p:oleObj",
    b"<p:contentPart",
    b"<p:graphicFrame",
    b"vbaProject",
    b"/media/",
    b"/embeddings/",
    b"/charts/",
    b"/diagrams/",
)


def _serialize(root) -> bytes:
    return etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)


def _scrub_core(data: bytes) -> bytes:
    root = etree.fromstring(data)
    for element in root.iter():
        if element.tag in CORE_CLEAR_TAGS:
            element.text = None
    return _serialize(root)


def _scrub_app(data: bytes) -> bytes:
    root = etree.fromstring(data)
    for element in root.iter():
        if element.tag in APP_CLEAR_TAGS:
            element.text = None
    return _serialize(root)


def _scrub_custom(data: bytes) -> bytes:
    root = etree.fromstring(data)
    for child in list(root):
        root.remove(child)
    return _serialize(root)


def _drop_thumbnail_relationships(data: bytes) -> bytes:
    root = etree.fromstring(data)
    changed = False
    for rel in list(root):
        if rel.tag == f"{{{REL_NS}}}Relationship" and "thumbnail" in rel.get("Target", "").lower():
            root.remove(rel)
            changed = True
    return _serialize(root) if changed else data


def _prune_relationships(data: bytes, *, strict: bool) -> bytes:
    """清理缩略图关系；严格模式再移除图片/链接/嵌入对象等关系，避免悬空引用残留敏感目标。"""

    root = etree.fromstring(data)
    changed = False
    for rel in list(root):
        if rel.tag != f"{{{REL_NS}}}Relationship":
            continue
        rel_type = rel.get("Type", "").rsplit("/", 1)[-1]
        target = rel.get("Target", "").lower()
        external = rel.get("TargetMode", "").lower() == "external"
        if "thumbnail" in target:
            root.remove(rel)
            changed = True
        elif strict and (rel_type in _STRICT_DROP_REL_TYPES or external):
            root.remove(rel)
            changed = True
    return _serialize(root) if changed else data


def _filter_content_types(data: bytes, skipped_names: set[str]) -> bytes:
    if not skipped_names:
        return data
    root = etree.fromstring(data)
    changed = False
    for element in list(root):
        if etree.QName(element).localname != "Override":
            continue
        part = element.get("PartName", "").lstrip("/")
        if part.lower() in skipped_names:
            root.remove(element)
            changed = True
    return _serialize(root) if changed else data


def _scrub_ppt_comment_authors(data: bytes) -> bytes:
    root = etree.fromstring(data)
    for element in root.iter():
        if etree.QName(element).localname == "cmAuthor":
            element.set("name", REDACTED_AUTHOR)
            element.set("initials", "XX")
    return _serialize(root)


def _group_text_nodes(root, node_tags: set[str], paragraph_tags: set[str]) -> list[list]:
    groups: dict[object, list] = {}
    order: list[object] = []
    for node in root.iter():
        if node.tag not in node_tags:
            continue
        parent = node.getparent()
        paragraph = None
        while parent is not None:
            if parent.tag in paragraph_tags:
                paragraph = parent
                break
            parent = parent.getparent()
        if paragraph is None:
            continue
        if paragraph not in groups:
            groups[paragraph] = []
            order.append(paragraph)
        groups[paragraph].append(node)
    return [groups[p] for p in order]


def _run_text(text: str, engine, counts: Counter[str], mode: str):
    if mode == "restore":
        result = engine.restore_text(text)
    else:
        result = engine.process_text(text, allocate=(mode == "redact"))
    counts.update(result.counts)
    return result


def _strip_word_visuals(root) -> None:
    """严格模式：移除所有图片/图形/对象占位，并把超链接退化为普通文字。"""

    for element in list(root.iter(W + "drawing", W + "pict", W + "object")):
        parent = element.getparent()
        if parent is not None:
            parent.remove(element)
    for link in list(root.iter(W + "hyperlink")):
        parent = link.getparent()
        if parent is None:
            continue
        index = parent.index(link)
        parent.remove(link)
        for offset, child in enumerate(list(link)):
            parent.insert(index + offset, child)


def _transform_word(
    data: bytes,
    engine,
    counts: Counter[str],
    *,
    scrub: bool,
    mode: str,
    strict: bool = False,
) -> bytes:
    root = etree.fromstring(data)
    if strict:
        _strip_word_visuals(root)
    for nodes in _group_text_nodes(root, {W + "t", W + "delText"}, {W + "p"}):
        full = "".join(node.text or "" for node in nodes)
        result = _run_text(full, engine, counts, mode)
        if result.replacements:
            apply_replacements_to_nodes(nodes, result.replacements)
    if scrub and mode == "redact":
        # 修订者、批注作者、人员卡片里的姓名/账号等属性不属于正文文本，单独清理。
        for element in root.iter():
            if not isinstance(element.tag, str):
                continue
            for attr in list(element.attrib):
                if not isinstance(attr, str):
                    continue
                local = etree.QName(attr).localname
                if local == "author":
                    element.set(attr, REDACTED_AUTHOR)
                elif local in {"initials", "userId"}:
                    element.set(attr, "XX")
                elif local in {"descr", "title"}:
                    element.set(attr, "")
    return _serialize(root)


def _strip_drawing_visuals(root) -> None:
    """严格模式：只保留有实际文字的文本形状与表格，删除图片、图表、媒体、装饰图形。"""

    def local(element) -> str:
        return etree.QName(element).localname if isinstance(element.tag, str) else ""

    def has_text(element) -> bool:
        return any((node.text or "").strip() for node in element.iter(A + "t"))

    # 图片、嵌入对象、内容部件、图表/图示等 graphicFrame；表格保留。
    for element in list(root.iter()):
        if not isinstance(element.tag, str):
            continue
        name = local(element)
        if name in {"pic", "oleObj", "contentPart"}:
            parent = element.getparent()
            if parent is not None:
                parent.remove(element)
        elif name == "graphicFrame":
            if element.find(".//" + A + "tbl") is None:
                parent = element.getparent()
                if parent is not None:
                    parent.remove(element)
        elif name in {"sp", "cxnSp"}:
            # 有图片填充或没有可见文字的装饰形状一律删除。
            if element.find(".//" + A + "blip") is not None or not has_text(element):
                parent = element.getparent()
                if parent is not None:
                    parent.remove(element)
        elif name in {"hlinkClick", "hlinkHover", "hlinkMouseOver"}:
            parent = element.getparent()
            if parent is not None:
                parent.remove(element)
    # 自底向上清理已空的组合形状。
    for element in list(root.iter(P + "grpSp"))[::-1]:
        keep = any(local(child) in {"sp", "graphicFrame", "grpSp"} for child in element.iter() if child is not element)
        if not keep:
            parent = element.getparent()
            if parent is not None:
                parent.remove(element)
    # 图形对象的替代文字、标题、名称可能残留单位名或内部路径。
    for element in root.iter(P + "cNvPr"):
        element.set("name", "内容")
        element.set("descr", "")
        element.set("title", "")


def _transform_drawing(
    data: bytes,
    engine,
    counts: Counter[str],
    mode: str,
    *,
    strict: bool = False,
) -> bytes:
    root = etree.fromstring(data)
    if strict:
        _strip_drawing_visuals(root)
    for nodes in _group_text_nodes(root, {A + "t"}, {A + "p"}):
        full = "".join(node.text or "" for node in nodes)
        result = _run_text(full, engine, counts, mode)
        if result.replacements:
            apply_replacements_to_nodes(nodes, result.replacements)
    return _serialize(root)


class OoxmlProcessor:
    kind = "word"  # 子类覆盖为 "ppt"

    def _should_transform(self, name: str, data: bytes) -> bool:
        raise NotImplementedError

    def _transform(self, name: str, data: bytes, engine, counts: Counter[str], *, scrub: bool, mode: str, strict: bool = False) -> bytes:
        raise NotImplementedError

    def _process(self, src: Path, dst: Path | None, engine, mode: str) -> FileOutcome:
        counts: Counter[str] = Counter()
        warnings: list[str] = []
        scrub = engine.config.scrub_metadata and dst is not None
        strict_apply = bool(engine.config.strict and scrub and mode == "redact")
        strict_visuals_found = False
        try:
            with zipfile.ZipFile(src, "r") as zin:
                names = zin.namelist()
                if strict_apply:
                    for info in zin.infolist():
                        lower = info.filename.lower()
                        if _STRICT_DROP_PART.match(info.filename):
                            strict_visuals_found = True
                        elif lower.endswith(".xml") and info.file_size < 20 * 1024 * 1024:
                            raw = zin.read(info.filename)
                            if any(marker in raw for marker in _STRICT_VISUAL_MARKERS):
                                strict_visuals_found = True
                    if strict_visuals_found:
                        warnings.append("已按严格模式处理视觉载体：图片、图表、嵌入对象、宏/缩略图等不再写入输出；保留文字与表格排版。")
                else:
                    if any(n.lower().endswith("vbaproject.bin") for n in names):
                        warnings.append("文件含 VBA 宏（宏代码原样保留，未审计）")
                    if any("/embeddings/" in n for n in names):
                        warnings.append("文件含嵌入对象（不随正文脱敏，请人工检查）")
                skipped_names: set[str] = {
                    info.filename.lower()
                    for info in zin.infolist()
                    if strict_apply and _STRICT_DROP_PART.match(info.filename)
                }
                if dst is not None:
                    with atomic_output(dst) as temp:
                        with zipfile.ZipFile(temp, "w") as zout:
                            for info in zin.infolist():
                                name = info.filename
                                lower_name = name.lower()
                                if scrub and name.lower().startswith("docprops/thumbnail."):
                                    continue
                                if strict_apply and _STRICT_DROP_PART.match(name):
                                    continue
                                data = zin.read(name)
                                if lower_name == "[content_types].xml":
                                    data = _filter_content_types(data, skipped_names)
                                elif lower_name.endswith(".rels"):
                                    data = _prune_relationships(data, strict=strict_apply)
                                if name.startswith(self._prefix()) and name.lower().endswith(".xml"):
                                    data = self._maybe_transform(name, data, engine, counts, scrub=scrub, mode=mode, strict=strict_apply)
                                elif name == "docProps/core.xml":
                                    if scrub:
                                        data = _scrub_core(data)
                                    else:
                                        data = self._maybe_transform(name, data, engine, counts, scrub=False, mode=mode, strict=strict_apply)
                                elif name == "docProps/app.xml":
                                    if scrub:
                                        data = _scrub_app(data)
                                    else:
                                        data = self._maybe_transform(name, data, engine, counts, scrub=False, mode=mode, strict=strict_apply)
                                elif name == "docProps/custom.xml" and scrub:
                                    data = _scrub_custom(data)
                                elif name == "ppt/commentAuthors.xml" and scrub:
                                    data = _scrub_ppt_comment_authors(data)
                                zout.writestr(info, data)
                else:
                    for info in zin.infolist():
                        name = info.filename
                        if name.startswith(self._prefix()) and name.lower().endswith(".xml"):
                            self._maybe_transform(name, zin.read(name), engine, counts, scrub=False, mode=mode, strict=False)
        except zipfile.BadZipFile as exc:
            raise ProcessingError("文件不是有效的 Office Open XML 包（可能已损坏或扩展名不符）") from exc
        except etree.XMLSyntaxError as exc:
            raise ProcessingError("Office 文件内部 XML 无法解析，已停止以避免生成损坏输出") from exc
        return FileOutcome(counts=counts, warnings=warnings)

    def _prefix(self) -> str:
        return "word/" if self.kind == "word" else "ppt/"

    def _maybe_transform(self, name: str, data: bytes, engine, counts: Counter[str], *, scrub: bool, mode: str, strict: bool) -> bytes:
        # docProps 等部件即使不满足文本节点条件，也可能需要清理作者属性。
        if not strict and not self._should_transform(name, data):
            return data
        return self._transform(name, data, engine, counts, scrub=scrub, mode=mode, strict=strict)

    def scan(self, src: Path, engine) -> FileOutcome:
        return self._process(src, None, engine, "scan")

    def redact(self, src: Path, dst: Path, engine) -> FileOutcome:
        return self._process(src, dst, engine, "redact")

    def restore(self, src: Path, dst: Path, engine) -> FileOutcome:
        return self._process(src, dst, engine, "restore")


class DocxProcessor(OoxmlProcessor):
    kind = "word"

    def _should_transform(self, name: str, data: bytes) -> bool:
        if not name.startswith("word/"):
            return False
        markers = (b"<w:t", b"<w:delText", b"<a:t", b"w:author", b"w:initials", b"userId")
        return any(marker in data for marker in markers)

    def _transform(self, name: str, data: bytes, engine, counts: Counter[str], *, scrub: bool, mode: str, strict: bool = False) -> bytes:
        return _transform_word(data, engine, counts, scrub=scrub, mode=mode, strict=strict)


class PptxProcessor(OoxmlProcessor):
    kind = "ppt"

    def _should_transform(self, name: str, data: bytes) -> bool:
        return name.startswith("ppt/") and b"<a:t" in data

    def _transform(self, name: str, data: bytes, engine, counts: Counter[str], *, scrub: bool, mode: str, strict: bool = False) -> bytes:
        return _transform_drawing(data, engine, counts, mode, strict=strict)

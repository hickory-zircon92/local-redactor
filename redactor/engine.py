"""识别、冲突消解、占位符替换与还原的核心引擎。"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass

from .config import Config, TokenFormat
from .mapping import MappingEntry, MappingStore
from .recognizers import CompiledRule, compile_rules


@dataclass(frozen=True)
class Detection:
    rule_id: str
    category: str
    priority: int
    start: int
    end: int
    original: str
    score: float


@dataclass(frozen=True)
class Replacement:
    start: int
    end: int
    new_text: str
    category: str


@dataclass
class TextResult:
    text: str
    replacements: list[Replacement]
    counts: Counter[str]
    detections: list[Detection]


class RedactionEngine:
    def __init__(self, config: Config, mapping: MappingStore | None = None, *, allocate_tokens: bool = True):
        self.config = config
        self.rules: list[CompiledRule] = compile_rules(config)
        self.mapping = mapping or MappingStore(config.token)
        self.allocate_tokens = allocate_tokens
        self._restore_regex: re.Pattern[str] | None = None

    def detect(self, text: str) -> list[Detection]:
        if not text:
            return []
        candidates: list[Detection] = []
        for rule in self.rules:
            results = rule.recognizer.analyze(text, entities=[rule.entity_name], nlp_artifacts=None)
            for result in results:
                if result.start < 0 or result.end > len(text) or result.start >= result.end:
                    continue
                candidates.append(
                    Detection(
                        rule_id=rule.id,
                        category=rule.type,
                        priority=rule.priority,
                        start=result.start,
                        end=result.end,
                        original=text[result.start : result.end],
                        score=float(result.score),
                    )
                )
        return self._resolve(candidates)

    @staticmethod
    def _resolve(candidates: list[Detection]) -> list[Detection]:
        """优先级高者先占位；同优先级时长匹配优先，再按位置和规则 id 稳定排序。"""

        accepted: list[Detection] = []
        for candidate in sorted(
            candidates,
            key=lambda d: (-d.priority, -(d.end - d.start), d.start, d.rule_id),
        ):
            if all(candidate.end <= kept.start or candidate.start >= kept.end for kept in accepted):
                accepted.append(candidate)
        return sorted(accepted, key=lambda d: (d.start, d.end, d.rule_id))

    def process_text(self, text: str, *, allocate: bool | None = None) -> TextResult:
        """识别文本；allocate=True 时分配占位符并生成替换操作，否则仅统计。"""

        if allocate is None:
            allocate = self.allocate_tokens
        detections = self.detect(text)
        counts: Counter[str] = Counter()
        for detection in detections:
            counts[detection.category] += 1
        if not allocate or not detections:
            return TextResult(text=text, replacements=[], counts=counts, detections=detections)
        replacements: list[Replacement] = []
        for detection in detections:
            token = self.mapping.token_for(detection.category, detection.original, forbidden_text=text)
            replacements.append(
                Replacement(
                    start=detection.start,
                    end=detection.end,
                    new_text=token,
                    category=detection.category,
                )
            )
        return TextResult(text=apply_plain_replacements(text, replacements), replacements=replacements, counts=counts, detections=detections)

    # ---------- 还原 ----------
    def _get_restore_regex(self) -> re.Pattern[str]:
        if self._restore_regex is None:
            tokens = sorted((entry.token for entry in self.mapping.entries), key=len, reverse=True)
            if tokens:
                self._restore_regex = re.compile("|".join(re.escape(token) for token in tokens))
            else:
                self._restore_regex = re.compile(r"(?!)")
        return self._restore_regex

    def restore_text(self, text: str) -> TextResult:
        if not text or not self.mapping.entries:
            return TextResult(text=text, replacements=[], counts=Counter(), detections=[])
        replacements: list[Replacement] = []
        counts: Counter[str] = Counter()
        for match in self._get_restore_regex().finditer(text):
            entry = self.mapping.lookup_token(match.group())
            if entry is None:
                continue
            replacements.append(Replacement(start=match.start(), end=match.end(), new_text=entry.original, category=entry.type))
            counts[entry.type] += 1
        return TextResult(text=apply_plain_replacements(text, replacements), replacements=replacements, counts=counts, detections=[])


def apply_plain_replacements(text: str, replacements: list[Replacement]) -> str:
    if not replacements:
        return text
    pieces: list[str] = []
    cursor = 0
    for item in replacements:
        if item.start < cursor:
            raise ValueError("替换区间重叠或未排序")
        pieces.append(text[cursor : item.start])
        pieces.append(item.new_text)
        cursor = item.end
    pieces.append(text[cursor:])
    return "".join(pieces)


def apply_replacements_to_nodes(nodes: list, replacements: list[Replacement]) -> None:
    """把整段文本的替换操作分摊回多个 XML 文本节点，尽量保留原有格式。

    替换文本放在起始字符所在节点；被覆盖的其他节点只删除对应字符。
    nodes 必须按文档顺序排列，且各节点文本串联后就是传入识别引擎的字符串。
    """

    if not replacements:
        return
    xml_space = "{http://www.w3.org/XML/1998/namespace}space"
    ranges: list[tuple[int, int]] = []
    cursor = 0
    for node in nodes:
        length = len(node.text or "")
        ranges.append((cursor, cursor + length))
        cursor += length
    full = "".join(node.text or "" for node in nodes)
    for node, (ns, ne) in zip(nodes, ranges):
        if ns == ne:
            continue
        pieces: list[str] = []
        cur = ns
        for item in replacements:
            if item.end <= ns or item.start >= ne:
                continue
            if item.start > cur:
                pieces.append(full[cur : min(item.start, ne)])
            if ns <= item.start < ne:
                pieces.append(item.new_text)
            cur = max(cur, item.end)
            if cur >= ne:
                break
        if cur < ne:
            pieces.append(full[cur:ne])
        new_text = "".join(pieces)
        if new_text != (node.text or ""):
            node.text = new_text
            if new_text[:1].isspace() or new_text[-1:].isspace():
                node.set(xml_space, "preserve")

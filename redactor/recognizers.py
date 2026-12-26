"""把 YAML 规则编译为 Presidio PatternRecognizer。

这里直接使用 presidio_analyzer 的模式识别器，不实例化 AnalyzerEngine，
因此不会下载或加载 spaCy 大模型，也不需要联网。
"""

from __future__ import annotations

import re
from dataclasses import dataclass

import regex
from presidio_analyzer import Pattern, PatternRecognizer

from .config import Config, DictionaryRule, PatternRule
from .validators import VALIDATORS


class InvalidRuleRegex(ValueError):
    """词典拼接后的正则无法编译。"""


class ValidatedPatternRecognizer(PatternRecognizer):
    """携带校验器的 Presidio 模式识别器。"""

    def __init__(self, rule: PatternRule, entity_name: str):
        self.rule = rule
        self.validator = VALIDATORS[rule.validator] if rule.validator else None
        super().__init__(
            supported_entity=entity_name,
            name=f"local_redactor_{rule.id}",
            patterns=[Pattern(name=rule.id, regex=rule.pattern, score=rule.score)],
            # 不启用 Presidio 默认的 IGNORECASE；大小写由规则自身显式控制。
            global_regex_flags=regex.MULTILINE,
        )

    def validate_result(self, pattern_text: str) -> bool | None:
        if self.validator is None:
            return True
        return self.validator(pattern_text)


def _dictionary_regex(rule: DictionaryRule) -> str:
    terms = sorted(rule.terms, key=len, reverse=True)
    alternation = "|".join(re.escape(term) for term in terms)
    pattern = f"(?:{alternation})"
    if not rule.case_sensitive:
        pattern = f"(?i:{pattern})"
    if rule.whole_word:
        pattern = rf"(?<![A-Za-z0-9]){pattern}(?![A-Za-z0-9])"
    return pattern


@dataclass(frozen=True)
class CompiledRule:
    id: str
    type: str
    priority: int
    recognizer: PatternRecognizer
    entity_name: str
    kind: str  # "pattern" 或 "dictionary"
    term_count: int = 0


def _entity_name(rule_id: str) -> str:
    return f"LOCAL_REDACTOR_{rule_id.upper()}"


def compile_rules(config: Config) -> list[CompiledRule]:
    compiled: list[CompiledRule] = []
    for rule in config.rules:
        if not rule.enabled:
            continue
        entity = _entity_name(rule.id)
        compiled.append(
            CompiledRule(
                id=rule.id,
                type=rule.type,
                priority=rule.priority,
                recognizer=ValidatedPatternRecognizer(rule, entity),
                entity_name=entity,
                kind="pattern",
            )
        )
    for dictionary in config.dictionaries:
        if not dictionary.enabled or not dictionary.terms:
            continue
        entity = _entity_name(dictionary.id)
        regex_text = _dictionary_regex(dictionary)
        try:
            regex.compile(regex_text)
        except regex.error as exc:
            raise InvalidRuleRegex(f"词典 {dictionary.id} 无法编译为正则: {exc}") from exc
        recognizer = PatternRecognizer(
            supported_entity=entity,
            name=f"local_redactor_{dictionary.id}",
            patterns=[Pattern(name=dictionary.id, regex=regex_text, score=0.9)],
            global_regex_flags=regex.MULTILINE,
        )
        compiled.append(
            CompiledRule(
                id=dictionary.id,
                type=dictionary.type,
                priority=dictionary.priority,
                recognizer=recognizer,
                entity_name=entity,
                kind="dictionary",
                term_count=len(dictionary.terms),
            )
        )
    return compiled

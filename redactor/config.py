"""读取并校验规则配置。配置错误在启动时直接报出，不静默忽略。"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from .validators import VALIDATORS

_ID_RE = re.compile(r"^[a-z][a-z0-9_]{1,40}$")


class ConfigError(ValueError):
    """规则配置有误。"""


@dataclass(frozen=True)
class PatternRule:
    id: str
    type: str
    pattern: str
    priority: int = 50
    enabled: bool = True
    validator: str | None = None
    score: float = 0.85


@dataclass(frozen=True)
class DictionaryRule:
    id: str
    type: str
    file: Path
    priority: int = 100
    enabled: bool = True
    case_sensitive: bool = True
    whole_word: bool = False
    terms: tuple[str, ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class TokenFormat:
    format: str = "【{type}_{seq}】"
    seq_width: int = 3

    def render(self, category: str, seq: int) -> str:
        return self.format.format(type=category, seq=str(seq).zfill(self.seq_width))


@dataclass(frozen=True)
class Config:
    path: Path
    token: TokenFormat
    rules: tuple[PatternRule, ...]
    dictionaries: tuple[DictionaryRule, ...]
    scrub_metadata: bool = True
    strict: bool = False


def _require_mapping(obj: Any, where: str) -> dict[str, Any]:
    if not isinstance(obj, dict):
        raise ConfigError(f"{where} 必须是键值映射")
    return obj


def _check_known_keys(obj: dict[str, Any], allowed: set[str], where: str) -> None:
    unknown = set(obj) - allowed
    if unknown:
        raise ConfigError(f"{where} 含未知字段: {', '.join(sorted(map(str, unknown)))}")


def _read_terms(path: Path) -> tuple[str, ...]:
    if not path.is_file():
        raise ConfigError(f"词典文件不存在: {path}")
    try:
        lines = path.read_text(encoding="utf-8-sig").splitlines()
    except UnicodeDecodeError as exc:
        raise ConfigError(f"词典必须为 UTF-8 编码: {path}") from exc
    terms: list[str] = []
    seen: set[str] = set()
    for number, line in enumerate(lines, 1):
        term = line.strip()
        if not term or term.startswith("#"):
            continue
        if term in seen:
            continue
        seen.add(term)
        terms.append(term)
    return tuple(terms)


def load_config(path: str | Path) -> Config:
    config_path = Path(path).expanduser().resolve()
    if not config_path.is_file():
        raise ConfigError(f"规则文件不存在: {config_path}")
    try:
        raw = yaml.safe_load(config_path.read_text(encoding="utf-8-sig"))
    except yaml.YAMLError as exc:
        raise ConfigError(f"规则文件不是合法 YAML: {exc}") from exc
    raw = _require_mapping(raw, "规则文件根节点")
    _check_known_keys(raw, {"version", "token", "rules", "dictionaries", "privacy"}, "根节点")
    if raw.get("version") != 1:
        raise ConfigError("仅支持 version: 1")

    token_raw = _require_mapping(raw.get("token", {}), "token")
    _check_known_keys(token_raw, {"format", "seq_width"}, "token")
    token_format = TokenFormat(
        format=str(token_raw.get("format", "【{type}_{seq}】")),
        seq_width=int(token_raw.get("seq_width", 3)),
    )
    if "{type}" not in token_format.format or "{seq}" not in token_format.format:
        raise ConfigError("token.format 必须同时包含 {type} 和 {seq}")
    if not 1 <= token_format.seq_width <= 12:
        raise ConfigError("token.seq_width 必须在 1–12 之间")
    try:
        token_format.render("手机号", 1)
    except Exception as exc:  # noqa: BLE001 - 给出可读配置错误
        raise ConfigError(f"token.format 无法渲染: {exc}") from exc

    privacy_raw = _require_mapping(raw.get("privacy", {}), "privacy")
    _check_known_keys(privacy_raw, {"scrub_metadata", "strict"}, "privacy")
    scrub_metadata = bool(privacy_raw.get("scrub_metadata", True))
    strict = bool(privacy_raw.get("strict", False))

    rules: list[PatternRule] = []
    seen_ids: set[str] = set()
    for index, item in enumerate(raw.get("rules", []) or [], 1):
        where = f"rules[{index}]"
        item = _require_mapping(item, where)
        _check_known_keys(item, {"id", "type", "pattern", "priority", "enabled", "validator", "score"}, where)
        rule_id = str(item.get("id", ""))
        if not _ID_RE.match(rule_id):
            raise ConfigError(f"{where}.id 非法（需小写字母开头，仅含小写字母/数字/下划线）: {rule_id!r}")
        if rule_id in seen_ids:
            raise ConfigError(f"规则 id 重复: {rule_id}")
        seen_ids.add(rule_id)
        for required in ("type", "pattern"):
            if required not in item:
                raise ConfigError(f"{where} 缺少 {required}")
        validator = item.get("validator")
        if validator is not None and validator not in VALIDATORS:
            raise ConfigError(f"{where}.validator 未知: {validator!r}（可用: {', '.join(VALIDATORS)}）")
        try:
            re.compile(str(item["pattern"]))
        except re.error as exc:
            raise ConfigError(f"{where}.pattern 正则语法错误: {exc}") from exc
        score = float(item.get("score", 0.85))
        if not 0.0 <= score <= 1.0:
            raise ConfigError(f"{where}.score 必须在 0–1 之间")
        rules.append(
            PatternRule(
                id=rule_id,
                type=str(item["type"]).strip(),
                pattern=str(item["pattern"]),
                priority=int(item.get("priority", 50)),
                enabled=bool(item.get("enabled", True)),
                validator=validator,
                score=score,
            )
        )

    dictionaries: list[DictionaryRule] = []
    for index, item in enumerate(raw.get("dictionaries", []) or [], 1):
        where = f"dictionaries[{index}]"
        item = _require_mapping(item, where)
        _check_known_keys(item, {"id", "type", "file", "priority", "enabled", "case_sensitive", "whole_word"}, where)
        dict_id = str(item.get("id", ""))
        if not _ID_RE.match(dict_id):
            raise ConfigError(f"{where}.id 非法: {dict_id!r}")
        if dict_id in seen_ids:
            raise ConfigError(f"id 重复: {dict_id}")
        seen_ids.add(dict_id)
        for required in ("type", "file"):
            if required not in item:
                raise ConfigError(f"{where} 缺少 {required}")
        terms_path = (config_path.parent / str(item["file"])).resolve()
        terms = _read_terms(terms_path) if bool(item.get("enabled", True)) else ()
        dictionaries.append(
            DictionaryRule(
                id=dict_id,
                type=str(item["type"]).strip(),
                file=terms_path,
                priority=int(item.get("priority", 100)),
                enabled=bool(item.get("enabled", True)),
                case_sensitive=bool(item.get("case_sensitive", True)),
                whole_word=bool(item.get("whole_word", False)),
                terms=terms,
            )
        )

    if not any(rule.enabled for rule in rules) and not any(d.enabled and d.terms for d in dictionaries):
        raise ConfigError("没有任何已启用的识别规则或非空词典")
    for rule in rules:
        if not rule.type:
            raise ConfigError(f"规则 {rule.id} 的 type 不能为空")
    for dictionary in dictionaries:
        if not dictionary.type:
            raise ConfigError(f"词典 {dictionary.id} 的 type 不能为空")

    return Config(
        path=config_path,
        token=token_format,
        rules=tuple(rules),
        dictionaries=tuple(dictionaries),
        scrub_metadata=scrub_metadata,
        strict=strict,
    )

from __future__ import annotations

from collections import Counter
from pathlib import Path

import pytest
import yaml

from redactor.config import ConfigError, TokenFormat, load_config
from redactor.engine import RedactionEngine
from redactor.mapping import MappingError, MappingStore
from redactor.validators import id_card_check_digit, luhn_valid

VALID_ID = "11010519491231002X"


def test_builtin_detection_and_consistent_tokens(engine: RedactionEngine) -> None:
    text = (
        f"身份证 {VALID_ID}，手机 +86 138-0013-8000，备用 13800138000；"
        "银行卡 4111 1111 1111 1111；邮箱 zhang.san@example.com；固话 010-12345678。"
    )
    result = engine.process_text(text)
    assert result.counts == Counter({"身份证号": 1, "手机号": 2, "银行卡号": 1, "邮箱": 1, "固定电话": 1})
    assert "【身份证号_001】" in result.text
    assert result.text.count("【手机号_001】") == 1
    assert result.text.count("【手机号_002】") == 1
    assert "【银行卡号_001】" in result.text
    assert "【邮箱_001】" in result.text
    assert "【固定电话_001】" in result.text
    for original in [VALID_ID, "138-0013-8000", "13800138000", "4111 1111 1111 1111", "zhang.san@example.com", "010-12345678"]:
        assert original not in result.text
    # 同一原文再次出现时复用同一占位符
    second = engine.process_text("再次联系 13800138000")
    assert second.text == "再次联系 【手机号_002】"
    assert len(engine.mapping.entries) == 6


def test_scan_mode_does_not_allocate_tokens(engine_factory) -> None:
    engine = engine_factory(allocate=False)
    before = "电话 13800138000，邮箱 a@b.com"
    result = engine.process_text(before)
    assert result.text == before
    assert result.replacements == []
    assert result.counts == Counter({"手机号": 1, "邮箱": 1})
    assert engine.mapping.entries == []
    # 显式 allocate=True 才分配
    result2 = engine.process_text(before, allocate=True)
    assert "【手机号_001】" in result2.text
    assert len(engine.mapping.entries) == 2


def test_invalid_checksums_are_not_redacted(engine: RedactionEngine) -> None:
    text = "假证件 110105194912310020 假卡 4111111111111112 假信用代码 91350100M000100Y40"
    result = engine.process_text(text)
    assert result.counts == Counter()
    assert result.text == text


def test_dictionary_priority_and_longest_overlap(engine: RedactionEngine) -> None:
    text = "青松建设有限公司的张小眀不对，是张晓明；青松本人到场。青松建设有限公司与南山监理有限公司签订清风文化长廊建设项目，编号 HT-2026-001，联系 ACME Testing Ltd / ACME Lab。"
    result = engine.process_text(text)
    assert "【单位名称_001】的" in result.text  # 公司整体优先于其中的人名“青松”
    assert "【姓名_001】" in result.text
    assert "【姓名_002】本人" in result.text
    assert "【单位名称_002】" in result.text
    assert "【项目名称_001】" in result.text
    assert "【自定义敏感词_001】" in result.text
    assert "【自定义敏感词_002】" in result.text
    assert result.counts["单位名称"] == 4  # 青松建设有限公司出现两次同值同码，另有南山监理、ACME Testing Ltd
    assert result.text.count("【单位名称_001】") == 2
    assert "张小眀" in result.text  # 未入词典的错别字不会被猜测替换
    for original in ["青松建设有限公司", "张晓明", "李芳", "南山监理有限公司", "清风文化长廊建设项目", "HT-2026-001", "ACME Testing Ltd", "ACME Lab"]:
        assert original not in result.text


def test_id_card_wins_over_bank_card_when_both_match(engine: RedactionEngine) -> None:
    # 找一个同时通过身份证校验和 Luhn 的测试号码，验证高优先级证件规则整段胜出。
    candidate = None
    for seq in range(100, 1000):
        first17 = f"110105199001010{seq:03d}"[:17]
        # 固定前 14 位 + 3 位顺序码 = 17 位
        first17 = "11010519900101" + f"{seq:03d}"
        full = first17 + id_card_check_digit(first17)
        if luhn_valid(full):
            candidate = full
            break
    assert candidate is not None
    result = engine.process_text(f"号码 {candidate}")
    assert result.text == "号码 【身份证号_001】"
    assert result.counts == Counter({"身份证号": 1})


def test_token_collision_with_source_text_is_avoided(engine: RedactionEngine) -> None:
    text = "文档里本来就有【手机号_001】这段字，真正号码是 13800138000。"
    result = engine.process_text(text)
    assert "【手机号_001】这段字" in result.text
    assert "【手机号_002】" in result.text
    restored = engine.restore_text(result.text)
    assert restored.text == "文档里本来就有【手机号_001】这段字，真正号码是 13800138000。"


def test_persistent_mapping_across_runs_and_restore(engine_factory, tmp_path) -> None:
    mapping_path = tmp_path / "mapping" / "mapping.json"
    engine1 = engine_factory(mapping_path)
    result1 = engine1.process_text("甲方：张晓明，电话 13800138000，证件 " + VALID_ID)
    assert "【姓名_001】" in result1.text and "【手机号_001】" in result1.text
    engine1.mapping.save()
    assert mapping_path.is_file()
    payload = mapping_path.read_text(encoding="utf-8")
    assert "13800138000" in payload  # 映射表确实含敏感原文，因此必须单独保管
    assert "【手机号_001】" in payload

    engine2 = engine_factory(mapping_path)
    result2 = engine2.process_text("第二次：13800138000 / 13900139000 / 张晓明")
    assert "【手机号_001】 / 【手机号_002】 / 【姓名_001】" in result2.text
    engine2.mapping.save()

    # 用全新引擎和映射文件还原
    engine3 = engine_factory(mapping_path)
    assert engine3.restore_text(result2.text).text == "第二次：13800138000 / 13900139000 / 张晓明"
    assert engine3.restore_text(result1.text).text == "甲方：张晓明，电话 13800138000，证件 " + VALID_ID
    restored_counts = engine3.restore_text(result2.text).counts
    assert restored_counts == Counter({"手机号": 2, "姓名": 1})
    # 不含占位符的普通文本保持不变
    assert engine3.restore_text("普通文本 12345").text == "普通文本 12345"


def test_ephemeral_mapping_is_not_written(tmp_path) -> None:
    store = MappingStore(TokenFormat(), None)
    token = store.token_for("手机号", "13800138000")
    assert token == "【手机号_001】"
    store.save()  # 无路径时为空操作
    assert list(tmp_path.iterdir()) == []


def test_mapping_rollback_removes_only_new_allocations(engine_factory, tmp_path) -> None:
    engine = engine_factory(tmp_path / "mapping" / "mapping.json")
    engine.process_text("已成功文件 13800138000")
    engine.mapping.save()
    before = engine.mapping.snapshot()
    # 模拟处理失败文件期间已经分配了姓名和第二个手机号
    engine.process_text("失败文件 13800139000 张晓明")
    assert len(engine.mapping.entries) == 3
    engine.mapping.rollback(before)
    assert [(e.token, e.original) for e in engine.mapping.entries] == [("【手机号_001】", "13800138000")]
    # 回滚后序号也恢复，后续成功文件不会出现空洞，也不会复用错误原文
    result = engine.process_text("后续文件 13900139000 李芳")
    assert result.text == "后续文件 【手机号_002】 【姓名_001】"


def test_mapping_file_errors(tmp_path) -> None:
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    with pytest.raises(MappingError):
        MappingStore(TokenFormat(), bad)
    wrong = tmp_path / "wrong.json"
    wrong.write_text('{"version": 99, "entries": []}', encoding="utf-8")
    with pytest.raises(MappingError):
        MappingStore(TokenFormat(), wrong)


def test_custom_token_format_and_disabled_rule(tmp_path, rules_path) -> None:
    raw = yaml.safe_load(rules_path.read_text(encoding="utf-8"))
    raw["token"]["format"] = "[[{seq}:{type}]]"
    for rule in raw["rules"]:
        if rule["id"] == "email":
            rule["enabled"] = False
    for item in raw["dictionaries"]:
        item["enabled"] = False
    custom = rules_path
    custom.write_text(yaml.safe_dump(raw, allow_unicode=True, sort_keys=False), encoding="utf-8")
    engine = RedactionEngine(load_config(custom))
    result = engine.process_text("手机 13800138000，邮箱 a@b.com")
    assert result.text == "手机 [[001:手机号]]，邮箱 a@b.com"
    assert result.counts == Counter({"手机号": 1})


def test_invalid_config_is_rejected(tmp_path: Path, rules_path: Path) -> None:
    raw = yaml.safe_load(rules_path.read_text(encoding="utf-8"))
    raw["rules"][0]["validator"] = "no_such_validator"
    bad = tmp_path / "bad-validator.yaml"
    bad.write_text(yaml.safe_dump(raw, allow_unicode=True, sort_keys=False), encoding="utf-8")
    with pytest.raises(ConfigError, match="validator"):
        load_config(bad)

    raw = yaml.safe_load(rules_path.read_text(encoding="utf-8"))
    raw["rules"][0]["pattern"] = "(?P<broken"
    bad_regex = tmp_path / "bad-regex.yaml"
    bad_regex.write_text(yaml.safe_dump(raw, allow_unicode=True, sort_keys=False), encoding="utf-8")
    with pytest.raises(ConfigError, match="正则"):
        load_config(bad_regex)

    raw = yaml.safe_load(rules_path.read_text(encoding="utf-8"))
    raw["rules"][0]["typo_field"] = 1
    unknown = tmp_path / "unknown-field.yaml"
    unknown.write_text(yaml.safe_dump(raw, allow_unicode=True, sort_keys=False), encoding="utf-8")
    with pytest.raises(ConfigError, match="未知字段"):
        load_config(unknown)

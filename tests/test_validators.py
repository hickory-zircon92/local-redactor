from __future__ import annotations

import pytest

from redactor.validators import (
    id_card_check_digit,
    luhn_valid,
    uscc_check_digit,
    validate_bank_card,
    validate_email,
    validate_id_card_cn,
    validate_landline_cn,
    validate_mobile_cn,
    validate_uscc,
)


def test_mobile_formats() -> None:
    for value in ["13800138000", "+8613800138000", "+86 138-0013-8000", "0086 139 0013 9000", "8613700137000"]:
        assert validate_mobile_cn(value), value
    for value in ["12800138000", "1380013800", "138001380000", "02345678901"]:
        assert not validate_mobile_cn(value), value


def test_id_card_checksum_and_dates() -> None:
    assert validate_id_card_cn("11010519491231002X")
    assert validate_id_card_cn("11010519491231002x")
    assert not validate_id_card_cn("110105194912310020")
    assert not validate_id_card_cn("110105194913310021")
    assert not validate_id_card_cn("110105194902300023")  # 2 月 30 日，且校验位也不对
    # 15 位一代身份证：出生日期合法即可
    assert validate_id_card_cn("110105670401001")
    assert not validate_id_card_cn("110105671301001")
    # 构造一个合法 18 位号码后再验证
    first17 = "32010219920315001"
    assert validate_id_card_cn(first17 + id_card_check_digit(first17))


def test_bank_card_luhn() -> None:
    assert luhn_valid("4111111111111111")
    assert validate_bank_card("4111 1111 1111 1111")
    assert validate_bank_card("622202-1234567890128")
    assert validate_bank_card("6222021234567890128")
    assert not validate_bank_card("4111111111111112")
    assert not validate_bank_card("411111111111")  # 位数不足
    assert not validate_bank_card("0111111111111111")  # 不允许 0 开头


def test_email_and_landline() -> None:
    assert validate_email("zhang.san+test@example.com.cn")
    assert not validate_email("not-an-email")
    for value in ["010-12345678", "021 12345678", "(0755)12345678", "0571-1234567-123"]:
        assert validate_landline_cn(value), value
    for value in ["12345678", "400-123-4567", "010-123"]:
        assert not validate_landline_cn(value), value


def test_uscc_checksum() -> None:
    first17 = "91350100M000100Y4"
    good = first17 + uscc_check_digit(first17)
    assert validate_uscc(good)
    bad = first17 + ("0" if good[-1] != "0" else "1")
    assert not validate_uscc(bad)
    with pytest.raises(ValueError):
        uscc_check_digit("SHORT")


"""校验器：只接受通过校验的候选，降低“看起来像证件号”的误报。

每个校验器接收正则命中的原始字符串，返回 bool。规则文件通过名字引用它们。
新增校验器时，在本文件实现函数并登记到 VALIDATORS。
"""

from __future__ import annotations

import re
from datetime import date
from typing import Callable

_ID18_RE = re.compile(
    r"^[1-9]\d{5}(?P<year>(?:18|19|20)\d{2})(?P<month>0[1-9]|1[0-2])"
    r"(?P<day>0[1-9]|[12]\d|3[01])\d{3}[\dXx]$"
)
_ID15_RE = re.compile(
    r"^[1-9]\d{5}(?P<year>\d{2})(?P<month>0[1-9]|1[0-2])"
    r"(?P<day>0[1-9]|[12]\d|3[01])\d{3}$"
)
_ID_WEIGHTS = (7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2)
_ID_CHECK = "10X98765432"

_USCC_CHARS = "0123456789ABCDEFGHJKLMNPQRTUWXY"
_USCC_WEIGHTS = (1, 3, 9, 27, 19, 26, 16, 17, 20, 29, 25, 13, 8, 24, 10, 30, 28)
_USCC_RE = re.compile(r"^[0-9A-HJ-NPQRTUWXY]{18}$")


def _valid_date(year: int, month: int, day: int) -> bool:
    try:
        date(year, month, day)
    except ValueError:
        return False
    return True


def validate_mobile_cn(value: str) -> bool:
    """中国大陆手机号：去掉 +86 / 0086 / 86 前缀及空格后校验 11 位号段。"""

    digits = re.sub(r"[\s-]", "", value)
    digits = re.sub(r"^(?:\+?86|0086)", "", digits)
    return re.fullmatch(r"1[3-9]\d{9}", digits) is not None


def validate_id_card_cn(value: str) -> bool:
    """中华人民共和国居民身份证号码（18 位带校验位，兼容 15 位一代号码）。

    18 位：校验出生日期、校验码（GB 11643-1999）。
    15 位：校验出生日期（年月日均为数字，年份按 19xx 处理）。
    """

    value = value.strip()
    if _ID18_RE.match(value):
        m = _ID18_RE.match(value)
        assert m is not None
        if not _valid_date(int(m.group("year")), int(m.group("month")), int(m.group("day"))):
            return False
        total = sum(int(ch) * w for ch, w in zip(value[:17], _ID_WEIGHTS))
        return _ID_CHECK[total % 11] == value[17].upper()
    if _ID15_RE.match(value):
        m = _ID15_RE.match(value)
        assert m is not None
        return _valid_date(1900 + int(m.group("year")), int(m.group("month")), int(m.group("day")))
    return False


def luhn_valid(digits: str) -> bool:
    """Luhn（模 10）校验。"""

    if not digits.isdigit():
        return False
    total = 0
    parity = len(digits) % 2
    for index, ch in enumerate(digits):
        n = int(ch)
        if index % 2 == parity:
            n *= 2
            if n > 9:
                n -= 9
        total += n
    return total % 10 == 0


def validate_bank_card(value: str) -> bool:
    """银行卡候选：16–19 位数字，允许卡号内部有空格或连字符，通过 Luhn 校验。"""

    digits = re.sub(r"[ -]", "", value)
    if not re.fullmatch(r"[1-9]\d{15,18}", digits):
        return False
    return luhn_valid(digits)


def validate_email(value: str) -> bool:
    return re.fullmatch(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}", value) is not None


def validate_landline_cn(value: str) -> bool:
    """中国大陆固话：0 开头区号 3–4 位 + 7–8 位号码，可选分机号。"""

    return re.fullmatch(r"\(?0\d{2,3}\)?[-— ]?\d{7,8}(?:-\d{1,6})?", value) is not None


def validate_uscc(value: str) -> bool:
    """统一社会信用代码（GB 32100-2015，18 位带校验码）。"""

    value = value.upper()
    if not _USCC_RE.match(value):
        return False
    total = 0
    for ch, weight in zip(value[:17], _USCC_WEIGHTS):
        total += _USCC_CHARS.index(ch) * weight
    expected = _USCC_CHARS[(31 - total % 31) % 31]
    return value[17] == expected


VALIDATORS: dict[str, Callable[[str], bool]] = {
    "mobile_cn": validate_mobile_cn,
    "id_card_cn": validate_id_card_cn,
    "bank_card": validate_bank_card,
    "email": validate_email,
    "landline_cn": validate_landline_cn,
    "uscc": validate_uscc,
}


def id_card_check_digit(first17: str) -> str:
    """测试/生成校验位用：给定前 17 位返回正确的第 18 位。"""

    if not re.fullmatch(r"[1-9]\d{5}(?:18|19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{3}", first17):
        raise ValueError("前 17 位不是合法的身份证号前缀")
    total = sum(int(ch) * w for ch, w in zip(first17, _ID_WEIGHTS))
    return _ID_CHECK[total % 11]


def uscc_check_digit(first17: str) -> str:
    """测试/生成校验位用：给定前 17 位返回统一社会信用代码校验位。"""

    if len(first17) != 17 or any(ch not in _USCC_CHARS for ch in first17):
        raise ValueError("前 17 位包含统一社会信用代码不允许的字符")
    total = sum(_USCC_CHARS.index(ch) * w for ch, w in zip(first17, _USCC_WEIGHTS))
    return _USCC_CHARS[(31 - total % 31) % 31]

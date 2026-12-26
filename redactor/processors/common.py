"""处理器公共工具：结果对象、原子写出与错误类型。"""

from __future__ import annotations

import os
from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterator
from uuid import uuid4

from ..errors import ProcessingError, UnsupportedFormatError


@dataclass
class FileOutcome:
    counts: Counter[str] = field(default_factory=Counter)
    warnings: list[str] = field(default_factory=list)


@contextmanager
def atomic_output(dst: Path) -> Iterator[Path]:
    """先写同目录临时文件，成功后再原子替换，避免产生半截输出。"""

    dst = Path(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    temp = dst.parent / f".{dst.name}.{uuid4().hex}.tmp"
    try:
        yield temp
        if not temp.exists():
            raise ProcessingError("处理器没有生成输出文件")
        os.replace(temp, dst)
    finally:
        if temp.exists():
            temp.unlink()


# 延迟导入，避免循环依赖。
def redact_path(src: str | Path, dst: str | Path, engine) -> FileOutcome:
    from .registry import get_processor

    return get_processor(Path(src)).redact(Path(src), Path(dst), engine)


def scan_path(src: str | Path, engine) -> FileOutcome:
    from .registry import get_processor

    return get_processor(Path(src)).scan(Path(src), engine)


def restore_path(src: str | Path, dst: str | Path, engine) -> FileOutcome:
    from .registry import get_processor

    return get_processor(Path(src)).restore(Path(src), Path(dst), engine)

"""占位符分配与本地映射表。

映射表包含原始敏感值，属于高敏感文件。默认不落盘；只有显式指定
--mapping-dir 时才写入 <mapping-dir>/mapping.json。
"""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from .config import TokenFormat


class MappingError(ValueError):
    """映射表损坏或格式不兼容。"""


@dataclass
class MappingEntry:
    token: str
    type: str
    original: str

    def to_json(self) -> dict[str, str]:
        return {"token": self.token, "type": self.type, "original": self.original}


class MappingStore:
    """内存映射；path 非空时可持久化并在多次运行间复用同一占位符。"""

    def __init__(self, token_format: TokenFormat, path: str | Path | None = None):
        self.token_format = token_format
        self.path = Path(path) if path is not None else None
        self.entries: list[MappingEntry] = []
        self._by_value: dict[tuple[str, str], str] = {}
        self._by_token: dict[str, MappingEntry] = {}
        self._next_seq: dict[str, int] = {}
        if self.path is not None and self.path.exists():
            self._load()

    def _load(self) -> None:
        assert self.path is not None
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise MappingError(f"无法读取映射表 {self.path}: {exc}") from exc
        if not isinstance(data, dict) or data.get("version") != 1 or not isinstance(data.get("entries"), list):
            raise MappingError(f"映射表格式不正确或版本不支持: {self.path}")
        for item in data["entries"]:
            try:
                entry = MappingEntry(token=str(item["token"]), type=str(item["type"]), original=str(item["original"]))
            except (KeyError, TypeError) as exc:
                raise MappingError(f"映射表条目损坏: {self.path}") from exc
            key = (entry.type, entry.original)
            if entry.token in self._by_token or key in self._by_value:
                raise MappingError(f"映射表存在重复条目: {self.path}")
            self.entries.append(entry)
            self._by_token[entry.token] = entry
            self._by_value[key] = entry.token
            seq = self._sequence_of(entry.token, entry.type)
            if seq is not None:
                self._next_seq[entry.type] = max(self._next_seq.get(entry.type, 0), seq)

    def _sequence_of(self, token: str, category: str) -> int | None:
        """从 token 中提取序号；用户自定义格式无法解析时返回 None，新序号仍从计数递增。"""

        before, _, after = self.token_format.format.partition("{seq}")
        prefix = before.format(type=category)
        suffix = after.format(type=category)
        if not token.startswith(prefix) or not token.endswith(suffix):
            return None
        middle = token[len(prefix) : len(token) - len(suffix) if suffix else None]
        return int(middle) if middle.isdigit() else None

    def _new_token(self, category: str, forbidden_text: str | None) -> str:
        seq = self._next_seq.get(category, 0)
        while True:
            seq += 1
            token = self.token_format.render(category, seq)
            if token in self._by_token:
                continue
            if forbidden_text is not None and token in forbidden_text:
                continue
            self._next_seq[category] = seq
            return token

    def token_for(self, category: str, original: str, *, forbidden_text: str | None = None) -> str:
        key = (category, original)
        existing = self._by_value.get(key)
        if existing is not None:
            return existing
        token = self._new_token(category, forbidden_text)
        entry = MappingEntry(token=token, type=category, original=original)
        self.entries.append(entry)
        self._by_token[token] = entry
        self._by_value[key] = token
        return token

    def lookup_token(self, token: str) -> MappingEntry | None:
        return self._by_token.get(token)

    def snapshot(self) -> tuple[int, dict[str, int]]:
        """记录当前长度与序号计数，供单个文件失败时回滚新分配的映射。"""

        return len(self.entries), dict(self._next_seq)

    def rollback(self, snapshot: tuple[int, dict[str, int]]) -> None:
        """撤销快照之后新增的条目；已存在的映射不受影响。"""

        length, next_seq = snapshot
        for entry in self.entries[length:]:
            self._by_token.pop(entry.token, None)
            self._by_value.pop((entry.type, entry.original), None)
        del self.entries[length:]
        self._next_seq = dict(next_seq)

    def save(self) -> None:
        if self.path is None:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        now = datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")
        payload = {
            "version": 1,
            "warning": "此文件包含原始敏感数据，请与脱敏文件分开保管并限制访问。",
            "updated_at": now,
            "entries": [entry.to_json() for entry in self.entries],
        }
        text = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
        fd, tmp_name = tempfile.mkstemp(prefix=".mapping-", suffix=".tmp", dir=str(self.path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(text)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_name, self.path)
        finally:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)

    def reload_for_restore(self) -> None:
        """从磁盘重新读取，确保还原使用的是已持久化的映射。"""

        self.entries.clear()
        self._by_value.clear()
        self._by_token.clear()
        self._next_seq.clear()
        self._load()

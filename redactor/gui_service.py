"""图形界面使用的后台服务函数（与 Tkinter 解耦，便于单元测试）。"""

from __future__ import annotations

import os
import shutil
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Sequence

from .cli import _output_name
from .config import load_config
from .engine import RedactionEngine
from .errors import ProcessingError
from .mapping import MappingStore
from .processors import (
    REDACT_SUFFIXES,
    RESTORE_SUFFIXES,
    SCAN_SUFFIXES,
    redact_path,
    restore_path,
    scan_path,
)

SOURCE_ROOT = Path(__file__).resolve().parent.parent
# PyInstaller 打包后，只读随包资源位于 sys._MEIPASS；源码运行时就是项目根目录。
PROJECT_ROOT = Path(getattr(sys, "_MEIPASS", SOURCE_ROOT)) if getattr(sys, "frozen", False) else SOURCE_ROOT


def _is_writable_dir(path: Path) -> bool:
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / f".write-test-{os.getpid()}"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        return True
    except OSError:
        return False


def _prepare_working_root() -> Path:
    """源码运行使用项目目录；打包软件优先把可编辑词典放在 exe 同级的「工作数据」。

    若 exe 所在磁盘只读，则回退到当前用户的 LocalAppData，并在首次运行复制示例词典。
    """

    if not getattr(sys, "frozen", False):
        return SOURCE_ROOT
    candidates: list[Path] = []
    override = os.environ.get("LOCAL_REDACTOR_DATA", "").strip()
    if override:
        candidates.append(Path(override).expanduser())
    candidates.append(Path(sys.executable).resolve().parent / "工作数据")
    local_app = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    candidates.append(Path(local_app) / "LocalRedactor" / "工作数据")
    working: Path | None = None
    for candidate in candidates:
        if _is_writable_dir(candidate):
            working = candidate
            break
    if working is None:  # pragma: no cover - 极端的只读环境
        raise RuntimeError("找不到可写的数据目录，无法保存可编辑词典")
    bundled_rules = PROJECT_ROOT / "rules"
    working_rules = working / "rules"
    if not working_rules.exists() and bundled_rules.is_dir():
        shutil.copytree(bundled_rules, working_rules)
    return working


DATA_ROOT = _prepare_working_root()
STRICT_CONFIG = DATA_ROOT / "rules" / "strict-gov.yaml"
TERMS_DIR = DATA_ROOT / "rules" / "terms"


@dataclass(frozen=True)
class TermCategory:
    file: str
    title: str
    subtitle: str
    placeholder: str


TERM_CATEGORIES: tuple[TermCategory, ...] = (
    TermCategory("org_names.txt", "单位名称", "最高优先级 · 必须填写", "填写本单位、下属单位、关联单位的全称、简称、历史名称、英文名和常见错写。\n每行一个名称。"),
    TermCategory("department_names.txt", "内设机构", "科室、队所、专班", "填写内设科室、办公室、下属队所、领导小组、工作专班的名称与简称。\n每行一个。"),
    TermCategory("project_names.txt", "项目名称", "项目、标段、专项工作", "填写项目全称、简称、标段名、专项工作名称、内部代号。\n每行一个。"),
    TermCategory("person_names.txt", "人员姓名", "领导、经办人、联系人", "填写领导、经办人、联系人等所有相关人员的真实姓名，包括常见错别字。\n每行一个。"),
    TermCategory("addresses.txt", "地址地点", "办公地址、特定地点", "填写办公地址、门牌号、邮编、项目所在地、独特楼宇或会议室。\n每行一个。"),
    TermCategory("positions.txt", "职务称呼", "特定职务、职级、称谓", "填写需要一并隐藏的特定职务、职级或称谓组合。\n泛称是否隐藏由你判断。"),
    TermCategory("custom_terms.txt", "自定义敏感词", "系统名、内部提法、编号", "填写内部系统名、平台名、供应商名、合同号、内部简称、工作提法、行业代称等。\n每行一个。"),
)


def active_terms(text: str) -> list[str]:
    """与规则加载器一致：忽略空行和 # 注释，去重并保持顺序。"""

    result: list[str] = []
    seen: set[str] = set()
    for line in text.splitlines():
        term = line.strip()
        if not term or term.startswith("#") or term in seen:
            continue
        seen.add(term)
        result.append(term)
    return result


def read_term_file(terms_dir: Path, filename: str) -> str:
    path = terms_dir / filename
    if not path.is_file():
        return ""
    return path.read_text(encoding="utf-8-sig")


def count_terms(terms_dir: Path) -> dict[str, int]:
    counts: dict[str, int] = {}
    for category in TERM_CATEGORIES:
        counts[category.file] = len(active_terms(read_term_file(terms_dir, category.file)))
    return counts


def save_term_file(terms_dir: Path, filename: str, content: str) -> int:
    """保存单个词典并返回生效词条数。使用原子替换避免写一半损坏规则。"""

    allowed = {category.file for category in TERM_CATEGORIES}
    if filename not in allowed:
        raise ValueError(f"不允许的词典文件名: {filename}")
    terms_dir.mkdir(parents=True, exist_ok=True)
    normalized = content.replace("\r\n", "\n").replace("\r", "\n").rstrip("\n") + "\n"
    path = terms_dir / filename
    temp = terms_dir / f".{filename}.tmp"
    temp.write_text(normalized, encoding="utf-8", newline="\n")
    temp.replace(path)
    return len(active_terms(normalized))


def human_size(size: int) -> str:
    value = float(size)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{size} B"


@dataclass(frozen=True)
class InputFile:
    path: Path
    relative_dir: Path = Path(".")


@dataclass
class GuiResult:
    source: Path
    status: str
    output: Path | None = None
    counts: dict[str, int] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    error: str | None = None


StartCallback = Callable[[int, int, InputFile], None]
DoneCallback = Callable[[int, int, InputFile, GuiResult], None]


def _allocate_target(source: Path, relative_dir: Path, output_root: Path, used: set[Path], *, strict: bool) -> Path:
    directory = output_root / relative_dir if relative_dir != Path(".") else output_root
    name = _output_name(source.name, strict=strict)
    candidate = directory / name
    counter = 2
    while candidate.resolve() in used:
        path = Path(name)
        candidate = directory / f"{path.stem}_{counter}{path.suffix}"
        counter += 1
    used.add(candidate.resolve())
    return candidate


def _load_engine(config_path: Path, mapping_path: Path | None, *, allocate: bool) -> RedactionEngine:
    config = load_config(config_path)
    mapping = MappingStore(config.token, mapping_path) if mapping_path is not None else MappingStore(config.token)
    return RedactionEngine(config, mapping, allocate_tokens=allocate)


def scan_files(
    items: Sequence[InputFile],
    config_path: Path = STRICT_CONFIG,
    on_start: StartCallback | None = None,
    on_done: DoneCallback | None = None,
) -> list[GuiResult]:
    engine = _load_engine(config_path, None, allocate=False)
    results: list[GuiResult] = []
    total = len(items)
    for index, item in enumerate(items, 1):
        if on_start:
            on_start(index, total, item)
        try:
            outcome = scan_path(item.path, engine)
            result = GuiResult(source=item.path, status="ok", counts=dict(outcome.counts), warnings=list(outcome.warnings))
        except Exception as exc:  # noqa: BLE001
            message = str(exc) if isinstance(exc, ProcessingError) else f"{type(exc).__name__}: {exc}"
            result = GuiResult(source=item.path, status="error", error=message)
        results.append(result)
        if on_done:
            on_done(index, total, item, result)
    return results


def redact_files(
    items: Sequence[InputFile],
    config_path: Path = STRICT_CONFIG,
    output_root: Path | None = None,
    mapping_dir: Path | None = None,
    overwrite: bool = False,
    on_start: StartCallback | None = None,
    on_done: DoneCallback | None = None,
) -> list[GuiResult]:
    if output_root is None:
        raise ValueError("必须指定输出目录")
    config = load_config(config_path)
    mapping_path = mapping_dir / "mapping.json" if mapping_dir is not None else None
    engine = RedactionEngine(config, MappingStore(config.token, mapping_path), allocate_tokens=True)
    results: list[GuiResult] = []
    used: set[Path] = set()
    total = len(items)
    for index, item in enumerate(items, 1):
        if on_start:
            on_start(index, total, item)
        target = _allocate_target(item.path, item.relative_dir, output_root, used, strict=config.strict)
        existed_before = target.exists()
        if target.exists() and not overwrite:
            result = GuiResult(
                source=item.path,
                status="skipped_exists",
                output=target,
                error="输出文件已存在；请更换输出目录或勾选允许覆盖",
            )
            results.append(result)
            if on_done:
                on_done(index, total, item, result)
            continue
        snapshot = engine.mapping.snapshot()
        try:
            outcome = redact_path(item.path, target, engine)
            if mapping_path is not None:
                engine.mapping.save()
            result = GuiResult(
                source=item.path,
                status="ok",
                output=target,
                counts=dict(outcome.counts),
                warnings=list(outcome.warnings),
            )
        except Exception as exc:  # noqa: BLE001
            engine.mapping.rollback(snapshot)
            message = str(exc) if isinstance(exc, ProcessingError) else f"{type(exc).__name__}: {exc}"
            # 失败时可能已经写入部分输出；删除本次产生的未完成目标，避免误用。
            try:
                if not existed_before and target.exists() and not target.is_dir():
                    target.unlink()
            except OSError:
                pass
            result = GuiResult(source=item.path, status="error", output=None, error=message)
        results.append(result)
        if on_done:
            on_done(index, total, item, result)
    return results


def resolve_mapping_path(raw: str | Path) -> Path:
    path = Path(raw).expanduser()
    if path.is_dir():
        path = path / "mapping.json"
    return path.resolve()


def restore_files(
    items: Sequence[InputFile],
    config_path: Path,
    mapping: str | Path,
    output_root: Path,
    overwrite: bool = False,
    on_start: StartCallback | None = None,
    on_done: DoneCallback | None = None,
) -> list[GuiResult]:
    config = load_config(config_path)
    mapping_file = resolve_mapping_path(mapping)
    if not mapping_file.is_file():
        raise ProcessingError(f"找不到映射表: {mapping_file}")
    store = MappingStore(config.token, mapping_file)
    if not store.entries:
        raise ProcessingError("映射表为空，没有可还原的内容")
    engine = RedactionEngine(config, store, allocate_tokens=False)
    results: list[GuiResult] = []
    used: set[Path] = set()
    total = len(items)
    for index, item in enumerate(items, 1):
        if on_start:
            on_start(index, total, item)
        target = _allocate_target(item.path, item.relative_dir, output_root, used, strict=config.strict)
        existed_before = target.exists()
        if target.exists() and not overwrite:
            result = GuiResult(source=item.path, status="skipped_exists", output=target, error="输出文件已存在；请更换输出目录或勾选允许覆盖")
            results.append(result)
            if on_done:
                on_done(index, total, item, result)
            continue
        try:
            outcome = restore_path(item.path, target, engine)
            result = GuiResult(source=item.path, status="ok", output=target, counts=dict(outcome.counts), warnings=list(outcome.warnings))
        except Exception as exc:  # noqa: BLE001
            message = str(exc) if isinstance(exc, ProcessingError) else f"{type(exc).__name__}: {exc}"
            try:
                if not existed_before and target.exists() and not target.is_dir():
                    target.unlink()
            except OSError:
                pass
            result = GuiResult(source=item.path, status="error", output=None, error=message)
        results.append(result)
        if on_done:
            on_done(index, total, item, result)
    return results

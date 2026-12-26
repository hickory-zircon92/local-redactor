"""命令行入口：scan / redact / restore / rules。"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import __version__
from .config import Config, ConfigError, load_config
from .engine import RedactionEngine
from .mapping import MappingError, MappingStore
from .processors import (
    LEGACY_WORD_SUFFIXES,
    REDACT_SUFFIXES,
    RESTORE_SUFFIXES,
    SCAN_SUFFIXES,
    FileOutcome,
    ProcessingError,
    UnsupportedFormatError,
    redact_path,
    restore_path,
    scan_path,
)
from .recognizers import InvalidRuleRegex

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG = PROJECT_ROOT / "rules" / "redaction.yaml"


def _default_config() -> str:
    return os.environ.get("LOCAL_REDACTOR_CONFIG", str(DEFAULT_CONFIG))


class CliError(RuntimeError):
    pass


@dataclass
class FileReport:
    input: str
    status: str
    output: str | None = None
    counts: dict[str, int] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    error: str | None = None

    def to_json(self) -> dict[str, Any]:
        return {
            "input": self.input,
            "status": self.status,
            "output": self.output,
            "counts": self.counts,
            "warnings": self.warnings,
            "error": self.error,
        }


def _print(text: str = "", *, error: bool = False) -> None:
    print(text, file=sys.stderr if error else sys.stdout)


def _format_counts(counts: Counter[str] | dict[str, int]) -> str:
    if not counts:
        return "未命中"
    return "  ".join(f"{category}×{count}" for category, count in sorted(counts.items()))


def _is_relative_to(path: Path, other: Path) -> bool:
    try:
        path.relative_to(other)
        return True
    except ValueError:
        return False


@dataclass
class Job:
    src: Path
    dst: Path | None


def _output_name(name: str, *, strict: bool = False) -> str:
    """旧版 .doc/.wps 的输出容器统一升级为 .docx；严格模式去掉 .xlsm 的宏容器后缀。"""

    path = Path(name)
    if path.suffix.lower() in LEGACY_WORD_SUFFIXES:
        return path.stem + ".docx"
    if strict and path.suffix.lower() == ".xlsm":
        return path.stem + ".xlsx"
    return name


def _collect_jobs(
    inputs: list[str],
    *,
    suffixes: frozenset[str],
    output_root: Path | None,
    exclude_roots: list[Path],
    strict: bool = False,
) -> tuple[list[Job], list[FileReport]]:
    jobs: list[Job] = []
    problems: list[FileReport] = []
    seen_targets: set[Path] = set()
    excluded = [root.resolve() for root in exclude_roots if root is not None]
    for raw in inputs:
        source = Path(raw).expanduser()
        if not source.exists():
            problems.append(FileReport(input=raw, status="error", error="输入路径不存在"))
            continue
        if source.is_file():
            if source.name.startswith("~$"):
                problems.append(FileReport(input=raw, status="error", error="看起来是 Office 临时锁文件，已跳过"))
                continue
            if source.suffix.lower() not in suffixes:
                problems.append(FileReport(input=raw, status="error", error=f"不支持的格式: {source.suffix or '（无扩展名）'}"))
                continue
            dst = None
            if output_root is not None:
                dst = output_root / _output_name(source.name, strict=strict)
                if dst.resolve() == source.resolve():
                    problems.append(FileReport(input=raw, status="error", error="输出路径与输入相同；本工具拒绝原地覆盖原文件"))
                    continue
                if dst.resolve() in seen_targets:
                    problems.append(FileReport(input=raw, status="error", error=f"多个输入映射到同一输出路径: {dst}"))
                    continue
                seen_targets.add(dst.resolve())
            jobs.append(Job(source, dst))
            continue
        if source.is_dir():
            base = source.resolve()
            for candidate in sorted(source.rglob("*"), key=lambda p: str(p).lower()):
                if not candidate.is_file():
                    continue
                resolved = candidate.resolve()
                if any(_is_relative_to(resolved, root) for root in excluded):
                    continue
                if candidate.name.startswith("~$") or candidate.suffix.lower() not in suffixes:
                    continue
                dst = None
                if output_root is not None:
                    relative = candidate.relative_to(source)
                    dst = output_root / source.name / relative.parent / _output_name(relative.name, strict=strict)
                    if dst.resolve() == resolved:
                        problems.append(FileReport(input=str(candidate), status="error", error="输出路径与输入相同；拒绝原地覆盖"))
                        continue
                    if dst.resolve() in seen_targets:
                        problems.append(FileReport(input=str(candidate), status="error", error=f"多个输入映射到同一输出路径: {dst}"))
                        continue
                    seen_targets.add(dst.resolve())
                jobs.append(Job(candidate, dst))
            continue
        problems.append(FileReport(input=raw, status="error", error="既不是文件也不是目录"))
    return jobs, problems


def _load_engine(config_path: str, mapping_path: Path | None = None) -> RedactionEngine:
    config = load_config(config_path)
    mapping = MappingStore(config.token, mapping_path)
    return RedactionEngine(config, mapping, allocate_tokens=True)


def _cmd_scan(args) -> int:
    engine = _load_engine(args.config)
    jobs, reports = _collect_jobs(args.inputs, suffixes=SCAN_SUFFIXES, output_root=None, exclude_roots=[])
    if not jobs and not reports:
        _print("没有找到可扫描的文件。", error=True)
        return 1
    if not args.json:
        _print(f"规则文件: {engine.config.path}")
        _print(f"已启用识别器: {len(engine.rules)} 个（模式规则 {sum(r.kind == 'pattern' for r in engine.rules)}，词典 {sum(r.kind == 'dictionary' for r in engine.rules)}）")
    for job in jobs:
        try:
            outcome = scan_path(job.src, engine)
            reports.append(
                FileReport(
                    input=str(job.src),
                    status="ok",
                    counts=dict(outcome.counts),
                    warnings=outcome.warnings,
                )
            )
        except Exception as exc:  # noqa: BLE001 - 逐文件收集错误
            message = str(exc) if isinstance(exc, ProcessingError) else f"{type(exc).__name__}: {exc}"
            reports.append(FileReport(input=str(job.src), status="error", error=message))
    total = sum((sum(r.counts.values()) for r in reports if r.status == "ok"), 0)
    if args.json:
        _print(json.dumps({"command": "scan", "files": [r.to_json() for r in reports], "total_hits": total}, ensure_ascii=False, indent=2))
    else:
        for report in reports:
            if report.status == "ok":
                _print(f"[扫描] {report.input} | {_format_counts(report.counts)}")
            else:
                _print(f"[失败] {report.input} | {report.error}", error=True)
            for warning in report.warnings:
                _print(f"       注意: {warning}")
        _print("-" * 60)
        _print(f"扫描完成：{sum(r.status == 'ok' for r in reports)} 个成功，{sum(r.status == 'error' for r in reports)} 个失败；共发现 {total} 处候选敏感项。")
        _print("扫描只统计命中数量，不保存或打印原文，也不代表文件已经脱敏。")
    return 0 if all(r.status == "ok" for r in reports) else 1


def _cmd_redact(args) -> int:
    output_root = Path(args.output).expanduser()
    mapping_path = None
    if args.mapping_dir:
        mapping_path = Path(args.mapping_dir).expanduser().resolve() / "mapping.json"
    engine = _load_engine(args.config, mapping_path)
    jobs, reports = _collect_jobs(
        args.inputs,
        suffixes=REDACT_SUFFIXES,
        output_root=output_root,
        exclude_roots=[output_root, Path(args.mapping_dir).expanduser()] if args.mapping_dir else [output_root],
        strict=engine.config.strict,
    )
    if not jobs and not reports:
        _print("没有找到可处理的文件。", error=True)
        return 1
    if not args.json and not args.quiet:
        _print(f"规则文件: {engine.config.path}")
        _print(f"输出目录: {output_root.resolve()}")
        _print(f"占位符格式: {engine.config.token.format}（例: {engine.config.token.render('手机号', 1)}）")
    for job in jobs:
        assert job.dst is not None
        if job.dst.exists() and not args.overwrite:
            reports.append(FileReport(input=str(job.src), status="skipped_exists", output=str(job.dst), error="输出已存在；如需覆盖请加 --overwrite"))
            continue
        snapshot = engine.mapping.snapshot()
        try:
            outcome: FileOutcome = redact_path(job.src, job.dst, engine)
            if mapping_path is not None:
                engine.mapping.save()
            reports.append(
                FileReport(
                    input=str(job.src),
                    status="ok",
                    output=str(job.dst),
                    counts=dict(outcome.counts),
                    warnings=outcome.warnings,
                )
            )
        except Exception as exc:  # noqa: BLE001 - 逐文件隔离错误
            # 失败文件已分配的占位符不能带入后续文件，也不能被写入映射表。
            engine.mapping.rollback(snapshot)
            message = str(exc) if isinstance(exc, ProcessingError) else f"{type(exc).__name__}: {exc}"
            reports.append(FileReport(input=str(job.src), status="error", output=str(job.dst), error=message))
    ok_reports = [r for r in reports if r.status == "ok"]
    total_counts: Counter[str] = Counter()
    for report in ok_reports:
        total_counts.update(report.counts)
    if args.json:
        _print(
            json.dumps(
                {
                    "command": "redact",
                    "files": [r.to_json() for r in reports],
                    "total_counts": dict(total_counts),
                    "mapping_saved": bool(mapping_path) and bool(ok_reports),
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    else:
        for report in reports:
            if report.status == "ok":
                _print(f"[完成] {report.input} -> {report.output} | {_format_counts(report.counts)}")
            elif report.status == "skipped_exists":
                _print(f"[跳过] {report.input} | {report.error}")
            else:
                _print(f"[失败] {report.input} | {report.error}", error=True)
            for warning in report.warnings:
                _print(f"       注意: {warning}")
        if not args.quiet:
            _print("-" * 60)
            _print(
                f"脱敏完成：{len(ok_reports)} 个成功，{sum(r.status == 'skipped_exists' for r in reports)} 个因输出已存在而跳过，"
                f"{sum(r.status == 'error' for r in reports)} 个失败；共替换 {sum(total_counts.values())} 处。"
            )
            if mapping_path is not None:
                if ok_reports:
                    _print(f"映射表: {mapping_path}")
                    _print("提醒：映射表包含原始敏感值，请与脱敏文件分开保管并限制访问。")
                else:
                    _print("本次没有成功处理的文件，未写入映射表。")
            else:
                _print("未指定 --mapping-dir：占位符在本次运行内保持一致，但不会保存映射表，运行结束后无法还原。")
    if args.json_report:
        report_path = Path(args.json_report).expanduser()
        report_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "command": "redact",
            "config": str(engine.config.path),
            "files": [r.to_json() for r in reports],
            "total_counts": dict(total_counts),
            "mapping_saved": bool(mapping_path) and bool(ok_reports),
        }
        report_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return 0 if all(r.status in {"ok", "skipped_exists"} for r in reports) else 1


def _resolve_mapping_file(raw: str) -> Path:
    path = Path(raw).expanduser()
    if path.is_dir():
        path = path / "mapping.json"
    return path.resolve()


def _cmd_restore(args) -> int:
    config = load_config(args.config)
    mapping_file = _resolve_mapping_file(args.mapping)
    if not mapping_file.is_file():
        raise CliError(f"找不到映射表: {mapping_file}")
    mapping = MappingStore(config.token, mapping_file)
    if not mapping.entries:
        raise CliError("映射表为空，没有可还原的内容")
    engine = RedactionEngine(config, mapping, allocate_tokens=False)
    output_root = Path(args.output).expanduser()
    jobs, reports = _collect_jobs(
        args.inputs,
        suffixes=RESTORE_SUFFIXES,
        output_root=output_root,
        exclude_roots=[output_root],
    )
    if not jobs and not reports:
        _print("没有找到可还原的文件。", error=True)
        return 1
    if not args.json and not args.quiet:
        _print(f"映射表: {mapping_file}（{len(mapping.entries)} 条）")
        _print(f"还原输出目录: {output_root.resolve()}")
    for job in jobs:
        assert job.dst is not None
        if job.dst.exists() and not args.overwrite:
            reports.append(FileReport(input=str(job.src), status="skipped_exists", output=str(job.dst), error="输出已存在；如需覆盖请加 --overwrite"))
            continue
        try:
            outcome = restore_path(job.src, job.dst, engine)
            reports.append(
                FileReport(
                    input=str(job.src),
                    status="ok",
                    output=str(job.dst),
                    counts=dict(outcome.counts),
                    warnings=outcome.warnings,
                )
            )
        except Exception as exc:  # noqa: BLE001
            message = str(exc) if isinstance(exc, ProcessingError) else f"{type(exc).__name__}: {exc}"
            reports.append(FileReport(input=str(job.src), status="error", output=str(job.dst), error=message))
    ok_reports = [r for r in reports if r.status == "ok"]
    if args.json:
        _print(json.dumps({"command": "restore", "files": [r.to_json() for r in reports]}, ensure_ascii=False, indent=2))
    else:
        for report in reports:
            if report.status == "ok":
                _print(f"[还原] {report.input} -> {report.output} | {_format_counts(report.counts)}")
            elif report.status == "skipped_exists":
                _print(f"[跳过] {report.input} | {report.error}")
            else:
                _print(f"[失败] {report.input} | {report.error}", error=True)
            for warning in report.warnings:
                _print(f"       注意: {warning}")
        if not args.quiet:
            _print("-" * 60)
            _print(f"还原完成：{len(ok_reports)} 个成功，{sum(r.status == 'error' for r in reports)} 个失败。")
    return 0 if all(r.status in {"ok", "skipped_exists"} for r in reports) else 1


def _cmd_rules(args) -> int:
    config = load_config(args.config)
    _print(f"规则文件: {config.path}")
    _print("正则规则:")
    for rule in config.rules:
        status = "启用" if rule.enabled else "停用"
        _print(f"  [{status}] {rule.id} -> {rule.type}  优先级={rule.priority}  校验器={rule.validator or '无'}  {rule.pattern}")
    _print("词典规则:")
    for item in config.dictionaries:
        status = "启用" if item.enabled else "停用"
        _print(f"  [{status}] {item.id} -> {item.type}  优先级={item.priority}  词条数={len(item.terms)}  {item.file}")
    _print(f"占位符格式: {config.token.format}（例: {config.token.render('手机号', 1)}）")
    _print(f"清除元数据: {'是' if config.scrub_metadata else '否'}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="local-redactor",
        description="本地规则脱敏工具：默认完全离线，规则可编辑，支持扫描、脱敏和可逆还原。",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    subparsers = parser.add_subparsers(dest="command", required=True)

    def add_config_option(sub):
        sub.add_argument("--config", default=_default_config(), help=f"规则 YAML 文件（默认 {_default_config()}）")

    scan = subparsers.add_parser("scan", help="只扫描并统计命中数量，不写文件、不打印原文")
    scan.add_argument("inputs", nargs="+", help="文件或目录，可多个")
    add_config_option(scan)
    scan.add_argument("--json", action="store_true", help="以 JSON 输出机器可读结果")
    scan.set_defaults(func=_cmd_scan)

    redact = subparsers.add_parser("redact", help="脱敏并写入新的输出目录，永不修改原文件")
    redact.add_argument("inputs", nargs="+", help="文件或目录，可多个")
    redact.add_argument("-o", "--output", default="redacted_output", help="输出目录（默认 ./redacted_output）")
    redact.add_argument("--mapping-dir", help="保存 mapping.json 的目录；只有指定后占位符才可还原")
    add_config_option(redact)
    redact.add_argument("--overwrite", action="store_true", help="允许覆盖输出目录中已存在的同名文件")
    redact.add_argument("--json", action="store_true", help="以 JSON 输出结果")
    redact.add_argument("--json-report", help="同时把统计报告写入指定 JSON 文件")
    redact.add_argument("--quiet", action="store_true", help="只逐文件输出，不打印汇总说明")
    redact.set_defaults(func=_cmd_redact)

    restore = subparsers.add_parser("restore", help="用映射表把可逆格式恢复原文（PDF 不支持）")
    restore.add_argument("inputs", nargs="+", help="脱敏后的文件或目录")
    restore.add_argument("-o", "--output", default="restored_output", help="还原输出目录（默认 ./restored_output）")
    restore.add_argument("--mapping", required=True, help="mapping.json 路径，或包含 mapping.json 的目录")
    add_config_option(restore)
    restore.add_argument("--overwrite", action="store_true", help="允许覆盖已存在的还原输出")
    restore.add_argument("--json", action="store_true", help="以 JSON 输出结果")
    restore.add_argument("--quiet", action="store_true", help="只逐文件输出，不打印汇总说明")
    restore.set_defaults(func=_cmd_restore)

    rules = subparsers.add_parser("rules", help="显示当前生效的规则、词典词条数和占位符格式")
    add_config_option(rules)
    rules.set_defaults(func=_cmd_rules)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except (ConfigError, MappingError, CliError, InvalidRuleRegex) as exc:
        _print(f"错误: {exc}", error=True)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

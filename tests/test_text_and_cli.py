from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

import pytest

from redactor import cli
from redactor.config import load_config
from redactor.engine import RedactionEngine
from redactor.mapping import MappingStore
from redactor.processors import ProcessingError, ProcessingError as _PE, redact_path, restore_path, scan_path

PHONE = "13800138000"
EMAIL = "zhang.san@example.com"
PERSON = "张晓明"


def test_text_utf8_bom_crlf_and_json_validity(engine_factory, tmp_path: Path) -> None:
    mapping_path = tmp_path / "map" / "mapping.json"
    engine = engine_factory(mapping_path)
    src = tmp_path / "note.txt"
    original_text = f"联系人：{PERSON}\r\n手机：{PHONE}\r\n邮箱：{EMAIL}\r\n"
    src.write_bytes(b"\xef\xbb\xbf" + original_text.encode("utf-8"))
    out = tmp_path / "out" / "note.txt"
    outcome = redact_path(src, out, engine)
    assert outcome.counts == Counter({"姓名": 1, "手机号": 1, "邮箱": 1})
    engine.mapping.save()
    raw = out.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf")
    decoded = raw.decode("utf-8-sig")
    assert decoded == "联系人：【姓名_001】\r\n手机：【手机号_001】\r\n邮箱：【邮箱_001】\r\n"
    assert "\r\n" in decoded and "\n\n" not in decoded
    restorer = engine_factory(mapping_path)
    restored = tmp_path / "restored.txt"
    restore_path(out, restored, restorer)
    assert restored.read_bytes() == src.read_bytes()

    # JSON：占位符落在字符串值里，结构仍可解析
    jsrc = tmp_path / "data.json"
    jsrc.write_text(json.dumps({"name": PERSON, "phone": PHONE, "items": [EMAIL]}, ensure_ascii=False), encoding="utf-8")
    jout = tmp_path / "out" / "data.json"
    redact_path(jsrc, jout, engine_factory())
    parsed = json.loads(jout.read_text(encoding="utf-8"))
    assert parsed == {"name": "【姓名_001】", "phone": "【手机号_001】", "items": ["【邮箱_001】"]}


def test_text_gb18030_roundtrip(engine_factory, tmp_path: Path) -> None:
    mapping_path = tmp_path / "map" / "mapping.json"
    engine = engine_factory(mapping_path)
    src = tmp_path / "legacy.txt"
    original = f"旧编码文件：{PERSON}，电话 {PHONE}。".encode("gb18030")
    src.write_bytes(original)
    out = tmp_path / "out" / "legacy.txt"
    redact_path(src, out, engine)
    engine.mapping.save()
    assert "【姓名_001】" in out.read_bytes().decode("gb18030")
    restored = tmp_path / "restored.txt"
    restore_path(out, restored, engine_factory(mapping_path))
    assert restored.read_bytes() == original


def test_scan_plain_text_does_not_modify(engine, tmp_path: Path) -> None:
    src = tmp_path / "a.md"
    src.write_text(f"# 联系人\n{PERSON} {PHONE}\n", encoding="utf-8")
    before = src.read_bytes()
    outcome = scan_path(src, engine)
    assert outcome.counts == Counter({"姓名": 1, "手机号": 1})
    assert src.read_bytes() == before
    assert engine.mapping.entries == []


def test_cli_end_to_end_scan_redact_restore_and_report_is_safe(tmp_path: Path, capsys, rules_path: Path) -> None:
    src_dir = tmp_path / "in"
    src_dir.mkdir()
    src = src_dir / "说明.txt"
    original = f"项目联系人 {PERSON}，电话 {PHONE}，邮箱 {EMAIL}。\n"
    src.write_text(original, encoding="utf-8")
    out_dir = tmp_path / "out"
    map_dir = tmp_path / "map"
    report = tmp_path / "report.json"

    rc = cli.main(["scan", str(src), "--json", "--config", str(rules_path)])
    captured = capsys.readouterr()
    assert rc == 0
    scan_payload = json.loads(captured.out)
    assert scan_payload["total_hits"] == 3
    assert scan_payload["files"][0]["counts"] == {"姓名": 1, "手机号": 1, "邮箱": 1}
    assert PHONE not in captured.out and PERSON not in captured.out
    assert not out_dir.exists()

    rc = cli.main(["redact", str(src), "-o", str(out_dir), "--mapping-dir", str(map_dir), "--json-report", str(report), "--config", str(rules_path)])
    captured = capsys.readouterr()
    assert rc == 0
    redacted_file = out_dir / "说明.txt"
    redacted_text = redacted_file.read_text(encoding="utf-8")
    assert redacted_text == "项目联系人 【姓名_001】，电话 【手机号_001】，邮箱 【邮箱_001】。\n"
    for sensitive in [PHONE, EMAIL, PERSON]:
        assert sensitive not in captured.out  # 终端摘要不回显原文
        assert sensitive not in report.read_text(encoding="utf-8")  # 报告不含原文
    assert (map_dir / "mapping.json").is_file()
    report_payload = json.loads(report.read_text(encoding="utf-8"))
    assert report_payload["total_counts"] == {"姓名": 1, "手机号": 1, "邮箱": 1}
    assert report_payload["mapping_saved"] is True
    assert report_payload["files"][0]["status"] == "ok"

    # 默认不覆盖已有输出
    redacted_file.write_text("占位，不应被覆盖", encoding="utf-8")
    rc = cli.main(["redact", str(src), "-o", str(out_dir), "--mapping-dir", str(map_dir), "--json", "--config", str(rules_path)])
    captured = capsys.readouterr()
    assert rc == 0
    payload = json.loads(captured.out)
    assert payload["files"][0]["status"] == "skipped_exists"
    assert redacted_file.read_text(encoding="utf-8") == "占位，不应被覆盖"
    # 显式 --overwrite 才重写
    rc = cli.main(["redact", str(src), "-o", str(out_dir), "--mapping-dir", str(map_dir), "--overwrite", "--json", "--config", str(rules_path)])
    capsys.readouterr()
    assert rc == 0
    assert redacted_file.read_text(encoding="utf-8") == redacted_text

    restored_dir = tmp_path / "restored"
    rc = cli.main(["restore", str(redacted_file), "-o", str(restored_dir), "--mapping", str(map_dir), "--json", "--config", str(rules_path)])
    captured = capsys.readouterr()
    assert rc == 0
    restore_payload = json.loads(captured.out)
    assert restore_payload["files"][0]["status"] == "ok"
    assert restore_payload["files"][0]["counts"] == {"姓名": 1, "手机号": 1, "邮箱": 1}
    assert (restored_dir / "说明.txt").read_text(encoding="utf-8") == original


def test_cli_directory_batch_preserves_structure_and_shared_mapping(tmp_path: Path, capsys, rules_path: Path) -> None:
    in_dir = tmp_path / "资料"
    (in_dir / "子目录").mkdir(parents=True)
    (in_dir / "a.txt").write_text(f"甲 {PHONE} {PERSON}\n", encoding="utf-8")
    (in_dir / "子目录" / "b.md").write_text(f"乙 {PERSON} {PHONE}\n", encoding="utf-8")
    (in_dir / "忽略.bin").write_bytes(b"\x00\x01")
    out_dir = tmp_path / "out"
    map_dir = tmp_path / "map"
    rc = cli.main(["redact", str(in_dir), "-o", str(out_dir), "--mapping-dir", str(map_dir), "--json", "--config", str(rules_path)])
    captured = capsys.readouterr()
    assert rc == 0
    payload = json.loads(captured.out)
    assert len(payload["files"]) == 2 and all(f["status"] == "ok" for f in payload["files"])
    a = (out_dir / "资料" / "a.txt").read_text(encoding="utf-8")
    b = (out_dir / "资料" / "子目录" / "b.md").read_text(encoding="utf-8")
    assert a == "甲 【手机号_001】 【姓名_001】\n"
    # 同一映射跨文件复用同一占位符
    assert b == "乙 【姓名_001】 【手机号_001】\n"
    assert not (out_dir / "资料" / "忽略.bin").exists()
    # 再次把输出作为输入时，自动排除输出目录，避免递归处理自己的产物
    rc = cli.main(["scan", str(in_dir), "--json", "--config", str(rules_path)])
    capsys.readouterr()
    assert rc == 0


def test_cli_refuses_in_place_and_reports_unsupported(tmp_path: Path, capsys) -> None:
    src = tmp_path / "a.txt"
    content = f"电话 {PHONE}\n"
    src.write_text(content, encoding="utf-8")
    rc = cli.main(["redact", str(src), "-o", str(tmp_path)])
    captured = capsys.readouterr()
    assert rc == 1
    assert "拒绝原地覆盖" in (captured.out + captured.err)
    assert src.read_text(encoding="utf-8") == content

    unsupported = tmp_path / "旧表格.xls"
    unsupported.write_bytes(b"not-supported")
    rc = cli.main(["scan", str(unsupported)])
    captured = capsys.readouterr()
    assert rc == 1
    assert "不支持的格式" in (captured.out + captured.err)

    rc = cli.main(["redact", str(tmp_path / "不存在.txt"), "-o", str(tmp_path / "out")])
    captured = capsys.readouterr()
    assert rc == 1
    assert "输入路径不存在" in (captured.out + captured.err)


def test_cli_rules_and_bad_config(tmp_path: Path, capsys, rules_path: Path) -> None:
    rc = cli.main(["rules", "--config", str(rules_path)])
    captured = capsys.readouterr()
    assert rc == 0
    assert "id_card_cn" in captured.out and "词条数=3" in captured.out

    bad = tmp_path / "bad.yaml"
    bad.write_text("version: 1\nrules: []\n", encoding="utf-8")
    rc = cli.main(["scan", str(tmp_path), "--config", str(bad)])
    captured = capsys.readouterr()
    assert rc == 2
    assert "没有任何已启用的识别规则" in captured.err


def test_cli_restore_rejects_pdf(tmp_path: Path, capsys, rules_path: Path) -> None:
    # 先生成最小映射，确保是格式限制而不是映射缺失导致失败
    map_dir = tmp_path / "map"
    txt = tmp_path / "x.txt"
    txt.write_text(f"电话 {PHONE}", encoding="utf-8")
    assert cli.main(["redact", str(txt), "-o", str(tmp_path / "out"), "--mapping-dir", str(map_dir), "--config", str(rules_path)]) == 0
    capsys.readouterr()
    pdf = tmp_path / "x.pdf"
    pdf.write_bytes(b"%PDF-1.4")
    rc = cli.main(["restore", str(pdf), "-o", str(tmp_path / "restored"), "--mapping", str(map_dir), "--config", str(rules_path)])
    captured = capsys.readouterr()
    assert rc == 1
    assert "不支持的格式" in (captured.out + captured.err)

"""图形界面后台服务与 Tkinter 端到端测试（全部合成数据、临时目录）。"""

from __future__ import annotations

import time
from collections import Counter
from pathlib import Path

import pytest

from redactor import gui
from redactor import gui_service as svc
from redactor.gui_service import InputFile


def test_term_editor_service_ignores_comments_and_counts_active_terms(tmp_path: Path) -> None:
    content = "# 注释示例\n\n综合办公室\n测试单位\n综合办公室\n# 仍注释\n  另一个科  \n"
    count = svc.save_term_file(tmp_path, "org_names.txt", content)
    assert count == 3
    raw = svc.read_term_file(tmp_path, "org_names.txt")
    assert raw.endswith("\n")
    assert "# 注释示例" in raw and "测试单位" in raw
    assert svc.count_terms(tmp_path)["org_names.txt"] == 3
    # CRLF/CR 归一化
    count2 = svc.save_term_file(tmp_path, "person_names.txt", "虚构甲\r\n虚构乙\r虚构丙\r\n")
    assert count2 == 3
    assert "\r" not in svc.read_term_file(tmp_path, "person_names.txt")
    with pytest.raises(ValueError):
        svc.save_term_file(tmp_path, "not-allowed.txt", "x")


def test_gui_service_scan_redact_restore_and_rollback(rules_path: Path, tmp_path: Path) -> None:
    cfg = rules_path.parent / "strict-gov.yaml"
    src_dir = tmp_path / "in"
    (src_dir / "子目录").mkdir(parents=True)
    a = src_dir / "a.txt"
    b = src_dir / "子目录" / "b.txt"
    a_text = "综合办公室 张晓明 联系电话：13800138000 日期：2026年12月26日 金额：12345.67元\n"
    b_text = "项目：清风文化长廊建设项目 预算 500万元\n"
    a.write_text(a_text, encoding="utf-8")
    b.write_text(b_text, encoding="utf-8")
    items = [InputFile(a, Path("in")), InputFile(b, Path("in") / "子目录")]
    events: list[tuple[str, str]] = []
    scan = svc.scan_files(items, cfg, on_start=lambda i, n, it: events.append(("start", it.path.name)), on_done=lambda i, n, it, r: events.append(("done", it.path.name)))
    assert [r.status for r in scan] == ["ok", "ok"]
    assert scan[0].counts == {"内设机构": 1, "姓名": 1, "手机号": 1, "日期": 1, "金额": 1}
    assert scan[1].counts == {"项目名称": 1, "金额": 1}
    assert events[:2] == [("start", "a.txt"), ("done", "a.txt")]
    # 扫描不写任何文件
    assert list((tmp_path / "out").rglob("*")) == [] if (tmp_path / "out").exists() else True

    out_root = tmp_path / "out"
    map_dir = tmp_path / "map"
    events.clear()
    redacted = svc.redact_files(items, cfg, out_root, map_dir, on_start=lambda i, n, it: events.append(("start", it.path.name)), on_done=lambda i, n, it, r: events.append(("done", it.path.name)))
    assert [r.status for r in redacted] == ["ok", "ok"]
    assert len(events) == 4
    assert redacted[0].counts == scan[0].counts and redacted[1].counts == scan[1].counts
    out_a = out_root / "in" / "a.txt"
    out_b = out_root / "in" / "子目录" / "b.txt"
    assert redacted[0].output == out_a.resolve() or redacted[0].output == out_a
    assert out_a.is_file() and out_b.is_file()
    text_a = out_a.read_text(encoding="utf-8")
    assert "【内设机构_001】 【姓名_001】" in text_a
    assert "13800138000" not in text_a and "2026年12月26日" not in text_a and "12345.67" not in text_a
    text_b = out_b.read_text(encoding="utf-8")
    # 同一批次共享映射：a.txt 已占用【金额_001】，b.txt 的金额顺延为 002
    assert "【项目名称_001】" in text_b and "【金额_002】" in text_b and "500万元" not in text_b
    assert (map_dir / "mapping.json").is_file()
    # 原文绝不被修改
    assert a.read_text(encoding="utf-8") == a_text

    # 已存在输出时默认跳过，不覆盖
    out_a.write_text("KEEP-ME", encoding="utf-8")
    again = svc.redact_files([items[0]], cfg, out_root, map_dir)
    assert again[0].status == "skipped_exists"
    assert out_a.read_text(encoding="utf-8") == "KEEP-ME"
    # 覆盖开关生效
    again2 = svc.redact_files([items[0]], cfg, out_root, map_dir, overwrite=True)
    assert again2[0].status == "ok"
    assert "13800138000" not in out_a.read_text(encoding="utf-8")

    # 还原
    restore_root = tmp_path / "restored"
    restored = svc.restore_files([InputFile(out_a), InputFile(out_b, Path("in") / "子目录")], cfg, map_dir, restore_root)
    assert [r.status for r in restored] == ["ok", "ok"]
    assert restored[0].counts == Counter(scan[0].counts)
    assert (restore_root / "a.txt").read_text(encoding="utf-8") == a_text
    assert (restore_root / "in" / "子目录" / "b.txt").read_text(encoding="utf-8") == b_text
    # 映射路径既可是目录也可是文件
    assert svc.resolve_mapping_path(map_dir) == (map_dir / "mapping.json").resolve()
    with pytest.raises(Exception):
        svc.restore_files([InputFile(out_a)], cfg, tmp_path / "missing", restore_root / "x")


def _drive(app, timeout: float = 20.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        app.update()
        if not app._busy and app._events.empty():
            # 再运行一小段时间，确保 done 事件后的界面更新已处理
            for _ in range(3):
                app.update()
                time.sleep(0.03)
            return
        time.sleep(0.02)
    raise AssertionError("GUI 后台任务超时")


def test_gui_end_to_end_scan_redact_restore_without_messageboxes(rules_path: Path, tmp_path: Path, monkeypatch) -> None:
    cfg = rules_path.parent / "strict-gov.yaml"
    terms = rules_path.parent / "terms"
    monkeypatch.setattr(gui, "STRICT_CONFIG", cfg)
    monkeypatch.setattr(gui, "TERMS_DIR", terms)
    # 禁止测试弹出模态对话框
    for name in ("showinfo", "showwarning", "showerror"):
        monkeypatch.setattr(gui.messagebox, name, lambda *a, **k: None)
    monkeypatch.setattr(gui.messagebox, "askyesno", lambda *a, **k: True)

    src = tmp_path / "合成材料.txt"
    original = "综合办公室 张晓明 联系电话：13800138000 日期：2026年12月26日 金额：12345.67元 数量 3 项\n"
    src.write_text(original, encoding="utf-8")
    out_root = tmp_path / "gui_out"
    map_dir = tmp_path / "gui_map"
    restore_root = tmp_path / "gui_restore"

    app = gui.RedactorApp("redact")
    app.withdraw()
    try:
        app.update()
        assert sum(app._dict_counts.values()) > 0
        app.var_output.set(str(out_root))
        app.var_mapping.set(str(map_dir))
        app.var_auto_open.set(False)
        app.var_restore_auto_open.set(False)
        skipped: list[str] = []
        app._append_file(src, Path("."), skipped)
        app._update_file_hint()
        assert skipped == [] and len(app._files) == 1
        iid = next(iter(app._files))
        assert app.file_tree.set(iid, "state") == "待扫描"

        # 扫描预览
        app._start_scan()
        _drive(app)
        assert app.status_title.get() == "扫描完成"
        assert app.file_tree.set(iid, "state") == "✓ 扫描完成"
        assert "内设机构×1" in app.file_tree.set(iid, "hits") and "手机号×1" in app.file_tree.set(iid, "hits")
        assert "13800138000" not in app.log_text.get("1.0", "end")

        # 开始脱敏
        app._start_redact()
        _drive(app)
        assert app.status_title.get() == "脱敏完成"
        assert app.file_tree.set(iid, "state") == "✓ 已脱敏"
        out_file = out_root / "合成材料.txt"
        assert out_file.is_file()
        text = out_file.read_text(encoding="utf-8")
        for sensitive in ("综合办公室", "张晓明", "13800138000", "2026年12月26日", "12345.67", "3 项"):
            assert sensitive not in text
        assert "【内设机构_001】" in text and "【手机号_001】" in text
        assert (map_dir / "mapping.json").is_file()
        assert app.var_restore_mapping.get() == str(map_dir / "mapping.json")
        # 日志不含原文
        assert "13800138000" not in app.log_text.get("1.0", "end")

        # 还原页：添加文件 → 开始还原
        app.var_restore_mapping.set(str(map_dir / "mapping.json"))
        app.var_restore_output.set(str(restore_root))
        monkeypatch.setattr(gui.filedialog, "askopenfilenames", lambda **k: [str(out_file)])
        app._add_restore_files()
        assert len(app._restore_files) == 1
        app._start_restore()
        _drive(app)
        assert app.restore_status_title.get() == "还原完成"
        assert (restore_root / "合成材料.txt").read_text(encoding="utf-8") == original
        assert "13800138000" not in app.restore_log.get("1.0", "end")

        # 词典页：保存新词条 → 计数、徽标、横幅刷新，重新读取生效
        app._show_page("dict")
        app._select_category(svc.TERM_CATEGORIES[0])
        before = app._dict_counts["org_names.txt"]
        app.dict_editor.insert("end-1c", "\n新建测试单位\n")
        app._on_dict_modified()
        assert app._dict_dirty is True
        assert app._save_dict(silent=True) is True
        assert app._dict_counts["org_names.txt"] == before + 1
        assert app._dict_rows["org_names.txt"]["badge"].cget("text") == str(before + 1)
        assert "新建测试单位" in svc.read_term_file(terms, "org_names.txt")
        assert "共" in app.banner.winfo_children()[1].winfo_children()[0].cget("text")
    finally:
        app.destroy()

"""旧版 .doc/.wps → .docx：仅在 Windows 上尝试调用本机 WPS Writer 自动化接口。

使用独立的新 WPS 实例（DispatchEx）、隐藏窗口、只读打开源文件并禁用宏，
避免干扰用户已打开的 WPS 文档。转换只在临时目录进行，结束后自动删除。
"""

from __future__ import annotations

from pathlib import Path

from .errors import ProcessingError

WD_FORMAT_DOCX = 16
MSO_AUTOMATION_SECURITY_FORCE_DISABLE = 3


def convert_legacy_to_docx(src: Path, dst: Path) -> None:
    try:
        import win32com.client
    except Exception as exc:  # noqa: BLE001
        raise ProcessingError("旧版 Word/WPS 转换需要 Windows 与本机 WPS Writer（pywin32 未安装或不可用）") from exc

    app = None
    document = None
    try:
        try:
            app = win32com.client.DispatchEx("KWPS.Application")
            app.Visible = False
            app.DisplayAlerts = 0
            try:
                app.AutomationSecurity = MSO_AUTOMATION_SECURITY_FORCE_DISABLE
            except Exception:  # noqa: BLE001
                pass
            document = app.Documents.Open(
                str(src.resolve()),
                ConfirmConversions=False,
                ReadOnly=True,
                AddToRecentFiles=False,
            )
            document.SaveAs2(str(dst.resolve()), FileFormat=WD_FORMAT_DOCX)
        except Exception as exc:  # noqa: BLE001 - COM 异常类型较多
            raise ProcessingError(
                f"旧版文档转换失败（{type(exc).__name__}）；请确认本机 WPS Writer 可用、文件未加密且未损坏"
            ) from exc
    finally:
        if document is not None:
            try:
                document.Close(False)
            except Exception:  # noqa: BLE001
                pass
            document = None
        if app is not None:
            try:
                app.Quit()
            except Exception:  # noqa: BLE001
                pass
            app = None

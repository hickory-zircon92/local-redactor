"""基础异常类型（独立模块，避免 OCR 与处理器包之间循环导入）。"""


class ProcessingError(RuntimeError):
    """单个文件无法安全处理。消息面向最终用户，不包含敏感原文。"""


class UnsupportedFormatError(ProcessingError):
    """格式不受支持或不应被当成可逆格式处理。"""

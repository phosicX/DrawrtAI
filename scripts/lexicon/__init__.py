"""词库种子抽取与清洗（#104，ADR-0009 §2）。"""


class LexiconError(RuntimeError):
    """词库脚本的输入/配置错误；消息里不放词条原文。"""

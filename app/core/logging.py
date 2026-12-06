"""日志：只允许出现哈希、分数、命中规则与 prompt_id。

提示词明文与图片内容**永远不写日志**（ADR-0002 / AGENTS.md §5）。需要记录某次输入时，
先过 `prompt_fingerprint()`，只用 12 位 sha256 前缀。
"""

from __future__ import annotations

import hashlib
import logging

LOGGER_NAME = "drawrtai"


def setup_logging(level: int | str = logging.INFO) -> logging.Logger:
    """给 `drawrtai` logger 装一个 stderr handler；重复调用不会叠 handler。"""

    logger = logging.getLogger(LOGGER_NAME)
    if not logger.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(
            logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s")
        )
        logger.addHandler(handler)
    logger.setLevel(level)
    return logger


def prompt_fingerprint(text: str) -> str:
    """提示词的可入日志指纹：sha256 前 12 位。"""

    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]
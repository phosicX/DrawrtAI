"""词库清洗的违禁词判定：复用审核的本地规则集（builtin + 本机 blocklist）。"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from app.services.text_gate import (
    BUILTIN_RULES,
    Blocklist,
    BlocklistError,
    TextGate,
    load_blocklist,
)
from scripts.lexicon import LexiconError


@dataclass(frozen=True, slots=True)
class ScanRules:
    """与审核共用的本地规则；`blocked` 只返回判定，不暴露命中的词。"""

    gate: TextGate

    def blocked(self, text: str) -> bool:
        return self.gate.review(text).blocked


def load_scan_rules(blocklist_path: Path) -> ScanRules:
    """读取本机 `var/moderation/blocklist.txt` 并叠加内置最小集。

    违禁词表不进仓库，也不提供仓库内的替代品：清洗是合并前的一次本地步骤，
    文件缺失时直接失败，而不是只用内置最小集悄悄跑完。
    """

    if not blocklist_path.is_file():
        raise LexiconError(
            f"违禁词表不存在：{blocklist_path}"
            "（本机运行时文件 var/moderation/blocklist.txt，不进仓库）"
        )
    try:
        external: Blocklist = load_blocklist(blocklist_path)
    except BlocklistError as exc:
        raise LexiconError(str(exc)) from exc
    if not external.loaded:
        raise LexiconError(f"违禁词表不可用：{blocklist_path}")
    gate = TextGate(builtin=BUILTIN_RULES, external=external)
    return ScanRules(gate=gate)

"""从参考 HTML 抽取 `window.PG_TAGS` 与中文别名表（#104）。

只做文本解析，**不执行任何 JS**：参考文件含成人向内容，而且带外部网络调用，
这里只读它里面的数据字面量。
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from scripts.lexicon import LexiconError

#: 一个分类对象：`{id: 'style', name: '…', icon: '…', tags: `en|zh\n…`}`。
#: 参考文件里既有双引号也有单引号（extra / text 两块），两种都认。
_CATEGORY_OBJECT = re.compile(
    r"\{\s*id:\s*['\"](?P<id>[a-z0-9_]+)['\"],\s*"
    r"name:\s*['\"](?P<name>[^'\"]*)['\"],\s*"
    r"icon:\s*['\"](?P<icon>[^'\"]*)['\"],\s*"
    r"tags:\s*`(?P<tags>[^`]*)`\s*\}",
    re.S,
)
_SCRIPT_BLOCK = re.compile(r"<script[^>]*>(?P<body>.*?)</script>", re.S)
_PG_TAGS_MARK = "window.PG_TAGS"


class ReferenceFormatError(LexiconError):
    """参考 HTML 的结构不是预期的 `PG_TAGS` 19 类 + 中文别名表。"""


@dataclass(frozen=True, slots=True)
class RawTag:
    """参考文件里的一条 `en|zh`。"""

    en: str
    zh: str


@dataclass(frozen=True, slots=True)
class ReferenceCategory:
    """`window.PG_TAGS` 里的一个分类。"""

    id: str
    name: str
    tags: tuple[RawTag, ...]
    malformed_lines: int


@dataclass(frozen=True, slots=True)
class ZhEntry:
    """`PG_EXTRA_ZH` / `PG_ZH_SYNONYM` 的一行：`中文|english`。"""

    zh: str
    en: str


@dataclass(frozen=True, slots=True)
class ReferenceLexicon:
    """参考文件里与词库种子有关的三块数据。"""

    categories: tuple[ReferenceCategory, ...]
    extra_zh: tuple[ZhEntry, ...]
    synonyms: tuple[ZhEntry, ...]
    malformed_extra_zh: int
    malformed_synonyms: int


def _parse_pipe_lines(raw: str) -> tuple[list[tuple[str, str]], int]:
    """按 `左|右` 拆行；空行跳过，缺 `|` 或任一侧为空记为 malformed。"""

    pairs: list[tuple[str, str]] = []
    malformed = 0
    for line in raw.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if "|" not in stripped:
            malformed += 1
            continue
        left, right = stripped.split("|", 1)
        left, right = left.strip(), right.strip()
        if not left or not right:
            malformed += 1
            continue
        pairs.append((left, right))
    return pairs, malformed


def _parse_tag_lines(raw: str) -> tuple[tuple[RawTag, ...], int]:
    pairs, malformed = _parse_pipe_lines(raw)
    return tuple(RawTag(en=en, zh=zh) for en, zh in pairs), malformed


def _parse_zh_entries(raw: str) -> tuple[tuple[ZhEntry, ...], int]:
    pairs, malformed = _parse_pipe_lines(raw)
    return tuple(ZhEntry(zh=zh, en=en) for zh, en in pairs), malformed


def _template_literal(html: str, name: str) -> str:
    pattern = re.compile(rf"window\.{name}\s*=\s*`(?P<value>[^`]*)`", re.S)
    match = pattern.search(html)
    if match is None:
        raise ReferenceFormatError(f"没有找到 window.{name} 的字面量")
    return match.group("value")


def extract_reference(html: str) -> ReferenceLexicon:
    """解析参考 HTML；结构不对时抛 `ReferenceFormatError`（不执行脚本）。"""

    categories: list[ReferenceCategory] = []
    for script in _SCRIPT_BLOCK.findall(html):
        if _PG_TAGS_MARK not in script:
            continue
        for match in _CATEGORY_OBJECT.finditer(script):
            tags, malformed = _parse_tag_lines(match.group("tags"))
            categories.append(
                ReferenceCategory(
                    id=match.group("id"),
                    name=match.group("name"),
                    tags=tags,
                    malformed_lines=malformed,
                )
            )
    if not categories:
        raise ReferenceFormatError("没有找到 window.PG_TAGS 分类对象")
    ids = [category.id for category in categories]
    if len(ids) != len(set(ids)):
        raise ReferenceFormatError("window.PG_TAGS 里有重复的分类 id")

    extra_zh, malformed_extra_zh = _parse_zh_entries(_template_literal(html, "PG_EXTRA_ZH"))
    synonyms, malformed_synonyms = _parse_zh_entries(
        _template_literal(html, "PG_ZH_SYNONYM")
    )
    return ReferenceLexicon(
        categories=tuple(categories),
        extra_zh=extra_zh,
        synonyms=synonyms,
        malformed_extra_zh=malformed_extra_zh,
        malformed_synonyms=malformed_synonyms,
    )

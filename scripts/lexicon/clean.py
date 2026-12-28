"""词库种子的清洗：白名单、违禁词扫描、去重、id 与中文别名（#104）。"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Protocol

from scripts.lexicon import LexiconError
from scripts.lexicon.extract import RawTag, ReferenceLexicon

SCHEMA_VERSION = "drawrtai.lexicon/1"
SOURCE_KIND = "reference-html"

#: 参考文件 19 个分类 id；顺序就是「其余分类」的去重先后顺序。
CATEGORY_WHITELIST: tuple[str, ...] = (
    "style",
    "artist",
    "composition",
    "camera",
    "lighting",
    "base",
    "body",
    "pose",
    "expression",
    "hair",
    "face",
    "clothing",
    "accessory",
    "environment",
    "weather",
    "props",
    "negative",
    "extra",
    "text",
)
NEGATIVE_CATEGORY = "negative"


class TermMatcher(Protocol):
    """违禁词判定接口；实现见 `scan.ScanRules`，测试可传合成实现。"""

    def blocked(self, text: str) -> bool: ...


@dataclass(slots=True)
class LexiconTag:
    """种子里的一个词条；`aliases_zh` 只参与检索，不是可选词条。"""

    id: str
    category: str
    en: str
    zh: str
    aliases_zh: list[str] = field(default_factory=list)


@dataclass(slots=True)
class CategoryCounts:
    """一个分类的清洗计数；报告只暴露这五个数字。"""

    extracted: int = 0
    malformed: int = 0
    blocked: int = 0
    duplicate: int = 0
    kept: int = 0

    def as_dict(self) -> dict[str, int]:
        return {
            "extracted": self.extracted,
            "malformed": self.malformed,
            "blocked": self.blocked,
            "duplicate": self.duplicate,
            "kept": self.kept,
        }


@dataclass(frozen=True, slots=True)
class CleanResult:
    tags: tuple[LexiconTag, ...]
    categories: dict[str, dict[str, int]]
    totals: dict[str, int]
    aliases: dict[str, int]


_NON_ALNUM = re.compile(r"[^a-z0-9]+")


def slugify(en: str) -> str:
    """`en` → 稳定 slug：小写、非字母数字折叠为 `_`；空串兜底为 `tag`。"""

    slug = _NON_ALNUM.sub("_", en.strip().lower()).strip("_")
    return slug or "tag"


def _validate_categories(reference: ReferenceLexicon) -> None:
    present = {category.id for category in reference.categories}
    allowed = set(CATEGORY_WHITELIST)
    unknown = sorted(present - allowed)
    if unknown:
        raise LexiconError(f"参考文件出现白名单外的分类：{', '.join(unknown)}")
    missing = [cid for cid in CATEGORY_WHITELIST if cid not in present]
    if missing:
        raise LexiconError(f"参考文件缺少白名单分类：{', '.join(missing)}")


def _attach_aliases(
    tags: tuple[LexiconTag, ...],
    reference: ReferenceLexicon,
    matcher: TermMatcher,
) -> dict[str, int]:
    by_key = {tag.en.lower(): tag for tag in tags}
    stats = {
        "extra_zh": len(reference.extra_zh),
        "synonyms": len(reference.synonyms),
        "malformed_extra_zh": reference.malformed_extra_zh,
        "malformed_synonyms": reference.malformed_synonyms,
        "matched": 0,
        "unmatched": 0,
        "blocked": 0,
        "duplicate": 0,
        "attached": 0,
    }
    for entry in (*reference.extra_zh, *reference.synonyms):
        tag = by_key.get(entry.en.lower())
        if tag is None:
            stats["unmatched"] += 1
            continue
        stats["matched"] += 1
        if matcher.blocked(entry.zh):
            stats["blocked"] += 1
            continue
        if entry.zh == tag.zh or entry.zh in tag.aliases_zh:
            stats["duplicate"] += 1
            continue
        tag.aliases_zh.append(entry.zh)
        stats["attached"] += 1
    return stats


def clean_reference(reference: ReferenceLexicon, matcher: TermMatcher) -> CleanResult:
    """清洗参考数据：先逐条扫描，再按 `negative` 优先去重，最后并入中文别名。"""

    _validate_categories(reference)
    counts = {cid: CategoryCounts() for cid in CATEGORY_WHITELIST}
    clean_by_category: dict[str, list[RawTag]] = {}
    for category in reference.categories:
        bucket = counts[category.id]
        bucket.extracted = len(category.tags)
        bucket.malformed = category.malformed_lines
        clean_tags: list[RawTag] = []
        for tag in category.tags:
            if matcher.blocked(tag.en) or matcher.blocked(tag.zh):
                bucket.blocked += 1
                continue
            clean_tags.append(tag)
        clean_by_category[category.id] = clean_tags

    # 去重优先级：negative 最先，其余按 19 类原顺序先到先得。
    priority = [
        NEGATIVE_CATEGORY,
        *(cid for cid in CATEGORY_WHITELIST if cid != NEGATIVE_CATEGORY),
    ]
    winners: dict[str, tuple[str, int]] = {}
    for cid in priority:
        for index, tag in enumerate(clean_by_category[cid]):
            key = tag.en.lower()
            if key in winners:
                counts[cid].duplicate += 1
                continue
            winners[key] = (cid, index)

    # 输出与 id 分配都按 19 类原顺序、类内原顺序，保证重跑结果稳定。
    output_tags: list[LexiconTag] = []
    used_ids: set[str] = set()
    for cid in CATEGORY_WHITELIST:
        for index, raw in enumerate(clean_by_category[cid]):
            key = raw.en.lower()
            if winners.get(key) != (cid, index):
                continue
            base = slugify(raw.en)
            candidate = base
            suffix = 2
            while candidate in used_ids:
                candidate = f"{base}_{suffix}"
                suffix += 1
            used_ids.add(candidate)
            output_tags.append(
                LexiconTag(id=candidate, category=cid, en=raw.en, zh=raw.zh)
            )
            counts[cid].kept += 1

    tags = tuple(output_tags)
    aliases = _attach_aliases(tags, reference, matcher)
    totals = {
        "extracted": sum(bucket.extracted for bucket in counts.values()),
        "malformed": sum(bucket.malformed for bucket in counts.values()),
        "blocked": sum(bucket.blocked for bucket in counts.values()),
        "duplicate": sum(bucket.duplicate for bucket in counts.values()),
        "kept": sum(bucket.kept for bucket in counts.values()),
    }
    return CleanResult(
        tags=tags,
        categories={cid: bucket.as_dict() for cid, bucket in counts.items()},
        totals=totals,
        aliases=aliases,
    )


def build_seed(result: CleanResult, *, source_file: str) -> dict[str, Any]:
    """生成 `data/lexicon/tags.json` 的稳定结构。"""

    return {
        "schema_version": SCHEMA_VERSION,
        "source": {
            "kind": SOURCE_KIND,
            "file": source_file,
            "categories": len(CATEGORY_WHITELIST),
        },
        "tags": [
            {
                "id": tag.id,
                "category": tag.category,
                "en": tag.en,
                "zh": tag.zh,
                "aliases_zh": list(tag.aliases_zh),
            }
            for tag in result.tags
        ],
    }


def build_report(result: CleanResult) -> dict[str, Any]:
    """生成只含类别与计数的清洗报告（不含任何词条原文）。"""

    return {
        "schema_version": SCHEMA_VERSION,
        "categories": result.categories,
        "totals": result.totals,
        "aliases": result.aliases,
    }

"""词库模型共用的分类、长度与 slug 约定（#105，ADR-0009 §2 决定 6–8）。"""

from __future__ import annotations

import re
from enum import StrEnum


class LexiconCategory(StrEnum):
    """19 个白名单分类；顺序即去重优先级与公开列表的展示顺序。"""

    STYLE = "style"
    ARTIST = "artist"
    COMPOSITION = "composition"
    CAMERA = "camera"
    LIGHTING = "lighting"
    BASE = "base"
    BODY = "body"
    POSE = "pose"
    EXPRESSION = "expression"
    HAIR = "hair"
    FACE = "face"
    CLOTHING = "clothing"
    ACCESSORY = "accessory"
    ENVIRONMENT = "environment"
    WEATHER = "weather"
    PROPS = "props"
    NEGATIVE = "negative"
    EXTRA = "extra"
    TEXT = "text"


#: 与 `LexiconCategory` 同源；seed 清洗与运行时校验都只能认这一份。
CATEGORY_WHITELIST: tuple[str, ...] = tuple(category.value for category in LexiconCategory)
NEGATIVE_CATEGORY = LexiconCategory.NEGATIVE.value

#: 种子与 API 的 schema 版本。
SCHEMA_VERSION = "drawrtai.lexicon/1"

#: 管理员写入与种子导入共用的长度边界（去首尾空白后按字符数算）。
EN_MAX_CHARS = 200
ZH_MAX_CHARS = 200
ID_MAX_CHARS = 255
#: Pydantic 对原始字符串的宽松上限；真正的 1–200 字边界在服务层去首尾空白后判。
RAW_INPUT_MAX_CHARS = 1000

#: 种子没有管理员账号，`created_by/updated_by` 为 NULL，昵称快照记这个哨兵值。
SEED_ACTOR_NICKNAME = "seed"

_NON_ALNUM = re.compile(r"[^a-z0-9]+")


def slugify(en: str) -> str:
    """`en` → 稳定 slug：小写、非 ASCII 字母数字折叠为 `_`；空串兜底为 `tag`。"""

    slug = _NON_ALNUM.sub("_", en.strip().lower()).strip("_")
    return slug or "tag"

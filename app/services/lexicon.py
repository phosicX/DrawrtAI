"""词库存储与管理员写入（#105，ADR-0009 §2 决定 9–11）。

数据库 `lexicon_tag` 是运行时真源。路由只翻译异常；分类、长度、重复、slug 与词库版本都在
这里。写操作统一先锁 `lexicon_meta` 单行，再改词条并递增版本，避免多个管理员并发写时
版本号丢更新。日志只记 tag id 与动作，绝不记词条全文。
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Protocol

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.clock import Clock
from app.db.engine import Database
from app.db.models import LexiconMeta
from app.db.models import LexiconTag as LexiconTagRow
from app.models.lexicon import (
    CATEGORY_WHITELIST,
    EN_MAX_CHARS,
    ID_MAX_CHARS,
    SCHEMA_VERSION,
    SEED_ACTOR_NICKNAME,
    ZH_MAX_CHARS,
    slugify,
)
from app.services.text_gate import TextGate

logger = logging.getLogger("drawrtai")

_CATEGORY_ORDER = {category: index for index, category in enumerate(CATEGORY_WHITELIST)}


class LexiconInvalid(ValueError):
    """词条校验失败：路由层转成 400 E_BAD_REQUEST；消息不回显词条原文。"""


class LexiconNotFound(LookupError):
    """词条不存在或已软删：路由层转成 404 E_NOT_FOUND。"""


class LexiconSeedError(ValueError):
    """种子 JSON 或导入冲突；消息只给序号 / 字段 / id，不回显词条原文。"""


@dataclass(frozen=True, slots=True)
class LexiconTagItem:
    """对外公开的一条词条；审计字段留在库里，不进入读响应。"""

    id: str
    category: str
    en: str
    zh: str
    aliases_zh: list[str]


@dataclass(frozen=True, slots=True)
class LexiconList:
    """公开读的结果：词条 + 当前词库版本。"""

    tags: list[LexiconTagItem]
    version: int


class LexiconReader(Protocol):
    """只读词库目录（检索 / MCP 只需要这一个方法）。"""

    def list_tags(self) -> LexiconList: ...


class LexiconIndexListener(Protocol):
    """管理员写入后的索引增量通知；实现方必须非阻塞且不抛异常给写入方。"""

    def schedule_upsert(self, tag_id: str) -> None: ...

    def schedule_delete(self, tag_id: str) -> None: ...


@dataclass(frozen=True, slots=True)
class SeedImportResult:
    """一次 seed 导入的计数；重复执行时 `inserted=0` 且版本不变。"""

    inserted: int
    skipped: int
    version: int


@dataclass(frozen=True, slots=True)
class _SeedTag:
    id: str
    category: str
    en: str
    zh: str
    aliases_zh: tuple[str, ...]


def _to_item(row: LexiconTagRow) -> LexiconTagItem:
    aliases = row.aliases_zh if isinstance(row.aliases_zh, list) else []
    return LexiconTagItem(
        id=row.id,
        category=row.category,
        en=row.en,
        zh=row.zh,
        aliases_zh=[str(alias) for alias in aliases],
    )


def load_lexicon_list(db: Database) -> LexiconList:
    """读全部启用词条与词库版本；检索、MCP 与公开列表共用这一份排序口径。"""

    with db.session_factory() as session:
        rows = list(
            session.scalars(
                select(LexiconTagRow).where(LexiconTagRow.deleted_at.is_(None))
            ).all()
        )
        meta = session.get(LexiconMeta, 1)
        version = int(meta.version) if meta is not None else 0
    rows.sort(
        key=lambda row: (_CATEGORY_ORDER.get(row.category, len(_CATEGORY_ORDER)), row.id)
    )
    return LexiconList(tags=[_to_item(row) for row in rows], version=version)


class LexiconCatalog:
    """只读词库目录：没有 `TextGate` 的调用方（检索、MCP）也能读到与公开列表一致的结果。"""

    def __init__(self, db: Database) -> None:
        self._db = db

    def list_tags(self) -> LexiconList:
        return load_lexicon_list(self._db)


def _clean_text(value: str, field: str, max_chars: int) -> str:
    stripped = value.strip()
    if not stripped:
        raise LexiconInvalid(f"{field}不能为空")
    if len(stripped) > max_chars:
        raise LexiconInvalid(f"{field}不能超过 {max_chars} 个字符")
    return stripped


def _bump_version(meta: LexiconMeta, now: datetime) -> int:
    meta.version = int(meta.version) + 1
    meta.updated_at = now
    return int(meta.version)


def _lock_meta(session: Session, now: datetime) -> LexiconMeta:
    meta = session.get(LexiconMeta, 1, with_for_update=True)
    if meta is not None:
        return meta
    try:
        with session.begin_nested():
            meta = LexiconMeta(id=1, version=0, updated_at=now)
            session.add(meta)
            session.flush()
        return meta
    except IntegrityError:
        # 两个首个写者并发创建单行：另一个赢了，回读并锁住它。
        existing = session.get(LexiconMeta, 1, with_for_update=True)
        if existing is None:
            raise
        return existing


def _parse_seed_document(payload: object) -> tuple[_SeedTag, ...]:
    if not isinstance(payload, dict):
        raise LexiconSeedError("词库种子顶层必须是对象")
    if payload.get("schema_version") != SCHEMA_VERSION:
        raise LexiconSeedError("词库种子的 schema_version 不受支持")
    raw_tags = payload.get("tags")
    if not isinstance(raw_tags, list):
        raise LexiconSeedError("词库种子的 tags 必须是数组")

    tags: list[_SeedTag] = []
    seen_ids: set[str] = set()
    seen_en: set[str] = set()
    for index, raw in enumerate(raw_tags, start=1):
        if not isinstance(raw, dict):
            raise LexiconSeedError(f"词库种子第 {index} 个词条必须是对象")
        if set(raw) != {"id", "category", "en", "zh", "aliases_zh"}:
            raise LexiconSeedError(f"词库种子第 {index} 个词条的字段不符合 schema")
        tag_id = raw["id"]
        category = raw["category"]
        en = raw["en"]
        zh = raw["zh"]
        aliases_raw = raw["aliases_zh"]
        if (
            not isinstance(tag_id, str)
            or not tag_id.strip()
            or len(tag_id) > ID_MAX_CHARS
        ):
            raise LexiconSeedError(f"词库种子第 {index} 个词条的 id 不合法")
        if not isinstance(category, str) or category not in CATEGORY_WHITELIST:
            raise LexiconSeedError(f"词库种子第 {index} 个词条的 category 不在白名单内")
        if not isinstance(en, str) or not en.strip():
            raise LexiconSeedError(f"词库种子第 {index} 个词条的 en 为空")
        if not isinstance(zh, str) or not zh.strip():
            raise LexiconSeedError(f"词库种子第 {index} 个词条的 zh 为空")
        clean_en = en.strip()
        clean_zh = zh.strip()
        if len(clean_en) > EN_MAX_CHARS:
            raise LexiconSeedError(f"词库种子第 {index} 个词条的 en 过长")
        if len(clean_zh) > ZH_MAX_CHARS:
            raise LexiconSeedError(f"词库种子第 {index} 个词条的 zh 过长")
        if not isinstance(aliases_raw, list):
            raise LexiconSeedError(f"词库种子第 {index} 个词条的 aliases_zh 不是数组")
        aliases: list[str] = []
        for alias in aliases_raw:
            if not isinstance(alias, str) or not alias.strip():
                raise LexiconSeedError(f"词库种子第 {index} 个词条的 aliases_zh 含空值")
            clean_alias = alias.strip()
            if len(clean_alias) > ZH_MAX_CHARS:
                raise LexiconSeedError(f"词库种子第 {index} 个词条的别名过长")
            if clean_alias not in aliases:
                aliases.append(clean_alias)
        normalized_id = tag_id.strip()
        if normalized_id in seen_ids:
            raise LexiconSeedError(f"词库种子内有重复的 id（第 {index} 个词条）")
        if clean_en.lower() in seen_en:
            raise LexiconSeedError(f"词库种子内有重复的 en（第 {index} 个词条）")
        seen_ids.add(normalized_id)
        seen_en.add(clean_en.lower())
        tags.append(
            _SeedTag(
                id=normalized_id,
                category=category,
                en=clean_en,
                zh=clean_zh,
                aliases_zh=tuple(aliases),
            )
        )
    return tuple(tags)


def import_seed(db: Database, clock: Clock, path: Path) -> SeedImportResult:
    """一次性、幂等地导入种子：按 id 跳过已有行（包括软删行），绝不覆盖。"""

    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise LexiconSeedError(f"读不了词库种子：{path}") from exc
    except UnicodeDecodeError as exc:
        raise LexiconSeedError("词库种子不是 UTF-8") from exc
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise LexiconSeedError("词库种子不是合法 JSON") from exc
    entries = _parse_seed_document(payload)

    now = clock.now()
    with db.session_factory() as session:
        meta = _lock_meta(session, now)
        existing_ids = set(session.scalars(select(LexiconTagRow.id)))
        existing_by_en = {
            en.lower(): tag_id
            for en, tag_id in session.execute(
                select(LexiconTagRow.en, LexiconTagRow.id)
            ).all()
        }
        inserted = 0
        skipped = 0
        for entry in entries:
            if entry.id in existing_ids:
                skipped += 1
                continue
            if entry.en.lower() in existing_by_en:
                raise LexiconSeedError(
                    f"种子词条 {entry.id} 的英文写法与现有词条冲突"
                )
            session.add(
                LexiconTagRow(
                    id=entry.id,
                    category=entry.category,
                    en=entry.en,
                    zh=entry.zh,
                    aliases_zh=list(entry.aliases_zh),
                    created_by=None,
                    created_by_nickname=SEED_ACTOR_NICKNAME,
                    created_at=now,
                    updated_by=None,
                    updated_by_nickname=SEED_ACTOR_NICKNAME,
                    updated_at=now,
                )
            )
            existing_ids.add(entry.id)
            existing_by_en[entry.en.lower()] = entry.id
            inserted += 1
        if inserted:
            _bump_version(meta, now)
        try:
            session.commit()
        except IntegrityError as exc:
            session.rollback()
            raise LexiconSeedError("种子与现有词库冲突，未写入任何行") from exc
        version = int(meta.version)

    return SeedImportResult(inserted=inserted, skipped=skipped, version=version)


class LexiconService:
    """词库读写服务；每个方法一个短事务。"""

    def __init__(
        self,
        db: Database,
        clock: Clock,
        text_gate: TextGate,
        index_listener: LexiconIndexListener | None = None,
    ) -> None:
        self._db = db
        self._clock = clock
        self._text_gate = text_gate
        self._index_listener = index_listener

    def bind_index_listener(self, listener: LexiconIndexListener | None) -> None:
        """运行时装上/替换索引增量通知（测试与 Runtime 在服务构造后接线）。"""

        self._index_listener = listener

    def list_tags(self) -> LexiconList:
        """全部启用词条（软删不可见），按 19 类白名单顺序、类内按 id 升序。"""

        return load_lexicon_list(self._db)

    def create(
        self,
        *,
        actor_id: int,
        actor_nickname: str,
        category: str,
        en: str,
        zh: str,
    ) -> LexiconTagItem:
        """新增词条：校验、生成不与现有 id 冲突的 slug、写审计并递增版本。"""

        if category not in CATEGORY_WHITELIST:
            raise LexiconInvalid("分类不在白名单内")
        clean_en = _clean_text(en, "英文写法", EN_MAX_CHARS)
        clean_zh = _clean_text(zh, "中文释义", ZH_MAX_CHARS)
        if self._text_gate.locally_blocked(clean_en) or self._text_gate.locally_blocked(clean_zh):
            raise LexiconInvalid("词条未通过文本审核")

        now = self._clock.now()
        with self._db.session_factory() as session:
            meta = _lock_meta(session, now)
            if self._en_taken(session, clean_en):
                raise LexiconInvalid("英文写法已存在")
            tag_id = self._next_id(session, clean_en)
            row = LexiconTagRow(
                id=tag_id,
                category=category,
                en=clean_en,
                zh=clean_zh,
                aliases_zh=[],
                created_by=actor_id,
                created_by_nickname=actor_nickname,
                created_at=now,
                updated_by=actor_id,
                updated_by_nickname=actor_nickname,
                updated_at=now,
            )
            session.add(row)
            _bump_version(meta, now)
            try:
                session.commit()
            except IntegrityError as exc:
                session.rollback()
                raise LexiconInvalid("英文写法已存在") from exc

        logger.info("lexicon tag created id=%s", tag_id)
        self._notify_upsert(tag_id)
        return _to_item(row)

    def update(
        self,
        tag_id: str,
        *,
        actor_id: int,
        actor_nickname: str,
        category: str | None = None,
        en: str | None = None,
        zh: str | None = None,
    ) -> LexiconTagItem:
        """编辑启用词条：id 不变；至少一个字段；成功写审计并递增版本。"""

        if category is None and en is None and zh is None:
            raise LexiconInvalid("至少提供一个要修改的字段")
        if category is not None and category not in CATEGORY_WHITELIST:
            raise LexiconInvalid("分类不在白名单内")
        clean_en = _clean_text(en, "英文写法", EN_MAX_CHARS) if en is not None else None
        clean_zh = _clean_text(zh, "中文释义", ZH_MAX_CHARS) if zh is not None else None

        now = self._clock.now()
        with self._db.session_factory() as session:
            meta = _lock_meta(session, now)
            row = session.get(LexiconTagRow, tag_id, with_for_update=True)
            if row is None or row.deleted_at is not None:
                raise LexiconNotFound(tag_id)
            next_category = category if category is not None else row.category
            next_en = clean_en if clean_en is not None else row.en
            next_zh = clean_zh if clean_zh is not None else row.zh
            if self._text_gate.locally_blocked(next_en) or self._text_gate.locally_blocked(
                next_zh
            ):
                raise LexiconInvalid("词条未通过文本审核")
            if clean_en is not None and self._en_taken(session, clean_en, excluding=tag_id):
                raise LexiconInvalid("英文写法已存在")

            row.category = next_category
            row.en = next_en
            row.zh = next_zh
            row.updated_by = actor_id
            row.updated_by_nickname = actor_nickname
            row.updated_at = now
            _bump_version(meta, now)
            try:
                session.commit()
            except IntegrityError as exc:
                session.rollback()
                raise LexiconInvalid("英文写法已存在") from exc

        logger.info("lexicon tag updated id=%s", tag_id)
        self._notify_upsert(tag_id)
        return _to_item(row)

    def delete(self, tag_id: str, *, actor_id: int, actor_nickname: str) -> None:
        """软删启用词条：保留行与审计快照；已删 / 不存在的目标回 NotFound。"""

        now = self._clock.now()
        with self._db.session_factory() as session:
            meta = _lock_meta(session, now)
            row = session.get(LexiconTagRow, tag_id, with_for_update=True)
            if row is None or row.deleted_at is not None:
                raise LexiconNotFound(tag_id)
            row.deleted_at = now
            row.deleted_by = actor_id
            row.deleted_by_nickname = actor_nickname
            row.updated_by = actor_id
            row.updated_by_nickname = actor_nickname
            row.updated_at = now
            _bump_version(meta, now)
            session.commit()

        logger.info("lexicon tag deleted id=%s", tag_id)
        self._notify_delete(tag_id)

    def _notify_upsert(self, tag_id: str) -> None:
        listener = self._index_listener
        if listener is None:
            return
        try:
            listener.schedule_upsert(tag_id)
        except Exception as exc:  # 索引同步问题绝不能弄挂管理员写入
            self._log_index_sync_failure(tag_id, "upsert", exc)

    def _notify_delete(self, tag_id: str) -> None:
        listener = self._index_listener
        if listener is None:
            return
        try:
            listener.schedule_delete(tag_id)
        except Exception as exc:
            self._log_index_sync_failure(tag_id, "delete", exc)

    def _log_index_sync_failure(
        self, tag_id: str, action: str, exc: Exception
    ) -> None:
        logger.warning(
            "lexicon index sync scheduling failed id=%s action=%s reason=%s",
            tag_id,
            action,
            type(exc).__name__,
        )

    def _en_taken(
        self, session: Session, en: str, *, excluding: str | None = None
    ) -> bool:
        statement = select(LexiconTagRow.id).where(func.lower(LexiconTagRow.en) == en.lower())
        if excluding is not None:
            statement = statement.where(LexiconTagRow.id != excluding)
        return session.scalar(statement.limit(1)) is not None

    def _next_id(self, session: Session, en: str) -> str:
        used = set(session.scalars(select(LexiconTagRow.id)))
        base = slugify(en)
        candidate = base
        suffix = 2
        while candidate in used:
            candidate = f"{base}_{suffix}"
            suffix += 1
        return candidate

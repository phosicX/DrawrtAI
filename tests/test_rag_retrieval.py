"""进程内检索接口（#106）：可注入 fake、混合合并、版本校验、降级与后台同步。"""

from __future__ import annotations

import logging
import threading
from collections.abc import Iterator, Sequence
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import select

from app.core.config import Settings
from app.db.engine import Database, build_engine
from app.db.models import Base, LexiconMeta
from app.db.models import LexiconTag as LexiconTagRow
from app.services.lexicon import LexiconCatalog, LexiconTagItem
from app.services.rag_embedding import REASON_TIMEOUT, EmbeddingUnavailable
from app.services.rag_service import RagRetrievalService
from app.services.rag_types import IndexMeta, VectorHit
from tests.helpers import sqlite_database_url, wait_until


def _tag(
    tag_id: str,
    *,
    category: str = "base",
    en: str | None = None,
    zh: str = "合成词",
    aliases: list[str] | None = None,
) -> LexiconTagItem:
    return LexiconTagItem(
        id=tag_id,
        category=category,
        en=en or tag_id,
        zh=zh,
        aliases_zh=list(aliases or []),
    )


def _insert_tags(db: Database, tags: Sequence[LexiconTagItem], *, version: int = 1) -> None:
    with db.session_factory() as session:
        meta = session.get(LexiconMeta, 1)
        if meta is None:
            meta = LexiconMeta(id=1, version=version)
            session.add(meta)
        else:
            meta.version = version
        for tag in tags:
            existing = session.get(LexiconTagRow, tag.id)
            if existing is not None:
                existing.en = tag.en
                existing.zh = tag.zh
                existing.category = tag.category
                existing.aliases_zh = list(tag.aliases_zh)
                existing.deleted_at = None
                continue
            session.add(
                LexiconTagRow(
                    id=tag.id,
                    category=tag.category,
                    en=tag.en,
                    zh=tag.zh,
                    aliases_zh=list(tag.aliases_zh),
                    created_by_nickname="seed",
                    updated_by_nickname="seed",
                )
            )
        session.commit()


def _set_version(db: Database, version: int) -> None:
    with db.session_factory() as session:
        meta = session.get(LexiconMeta, 1)
        assert meta is not None
        meta.version = version
        session.commit()


@pytest.fixture
def lexicon_db(tmp_path: Path) -> Iterator[Database]:
    settings = Settings(
        database_url=sqlite_database_url(tmp_path),
        data_dir=tmp_path / "var",
    )
    engine = build_engine(settings)
    Base.metadata.create_all(engine)
    engine.dispose()
    db = Database(settings)
    db.start()
    try:
        yield db
    finally:
        db.stop()


class FakeIndex:
    def __init__(
        self,
        *,
        meta: IndexMeta | None = None,
        hits: list[VectorHit] | None = None,
        model: str = "test-embedding",
    ) -> None:
        self.meta = meta
        self.hits = list(hits or [])
        self.model = model
        self.searches: list[tuple[str, int, str | None]] = []
        self.search_error: Exception | None = None
        self.upsert_error: Exception | None = None
        self.rebuilt: list[tuple[list[str], int, str]] = []
        self.upserted: list[str] = []
        self.deleted: list[str] = []
        self.closed = False
        self.gate: tuple[threading.Event, threading.Event] | None = None
        self._lock = threading.Lock()
        self.table_exists = meta is not None and meta.dimensions > 0
        self.actual_dimensions = 3

    # ---- TagIndex 协议 ----
    def read_meta(self) -> IndexMeta | None:
        return self.meta

    def write_meta(self, meta: IndexMeta) -> None:
        with self._lock:
            self.meta = meta

    def mark_dirty(self, model: str) -> None:
        if self.meta is None:
            self.meta = IndexMeta(model=model, dimensions=0, lexicon_version=-1, dirty=True)
        else:
            self.meta = replace(self.meta, dirty=True)

    def has_table(self) -> bool:
        return self.table_exists

    def vector_dimensions(self) -> int:
        return self.actual_dimensions if self.table_exists else 0

    def rebuild(self, tags: Sequence[LexiconTagItem], *, model: str, version: int) -> IndexMeta:
        if self.gate is not None:
            entered, release = self.gate
            entered.set()
            release.wait(timeout=5.0)
        self.rebuilt.append(([tag.id for tag in tags], version, model))
        self.table_exists = bool(tags)
        self.actual_dimensions = 3 if tags else 0
        self.meta = IndexMeta(model=model, dimensions=3, lexicon_version=version, dirty=False)
        return self.meta

    def delete(self, ids: Sequence[str]) -> None:
        self.deleted.extend(ids)

    def upsert(self, tags: Sequence[LexiconTagItem]) -> None:
        if self.upsert_error is not None:
            raise self.upsert_error
        self.upserted.extend(tag.id for tag in tags)

    def search(
        self, query: str, *, limit: int, category: str | None = None
    ) -> list[VectorHit]:
        self.searches.append((query, limit, category))
        if self.search_error is not None:
            raise self.search_error
        if category is None:
            return self.hits[:limit]
        return [
            hit
            for hit in self.hits
            if hit.tag_id in self._categories and self._categories[hit.tag_id] == category
        ][:limit]

    # 供 category 过滤测试使用：fake 需要知道词条分类。
    _categories: dict[str, str] = {}

    def close(self) -> None:
        self.closed = True


def _service(
    db: Database,
    index: FakeIndex | None,
    *,
    enabled: bool = True,
    model: str = "test-embedding",
) -> RagRetrievalService:
    return RagRetrievalService(
        LexiconCatalog(db), index=index, model=model, enabled=enabled
    )


def test_search_tags_requires_no_index_when_disabled(lexicon_db: Database) -> None:
    _insert_tags(lexicon_db, [_tag("cat")])
    index = FakeIndex()
    service = _service(lexicon_db, index, enabled=False)

    assert service.search_tags("cat") == []
    assert index.searches == []


def test_hybrid_merges_vector_and_keyword_without_duplicates(lexicon_db: Database) -> None:
    cat = _tag("cat", en="cat", zh="猫")
    dog = _tag("dog", en="dog", zh="狗")
    blue = _tag("blue", category="style", en="blue sky", zh="蓝天")
    _insert_tags(lexicon_db, [cat, dog, blue])
    index = FakeIndex(
        meta=IndexMeta(model="test-embedding", dimensions=3, lexicon_version=1),
        hits=[VectorHit("cat", 0.0), VectorHit("blue", 0.5), VectorHit("missing", 0.1)],
    )
    index._categories = {"cat": "base", "dog": "base", "blue": "style", "missing": "style"}
    service = _service(lexicon_db, index)

    results = service.search_tags("a cat", limit=6)

    assert [tag.id for tag in results] == ["cat", "blue"]
    assert index.searches == [("a cat", 18, None)]


def test_vector_only_hit_is_returned_and_category_filter_is_applied(
    lexicon_db: Database,
) -> None:
    cat = _tag("cat", en="cat", zh="猫")
    blue = _tag("blue", category="style", en="blue sky", zh="蓝天")
    _insert_tags(lexicon_db, [cat, blue])
    index = FakeIndex(
        meta=IndexMeta(model="test-embedding", dimensions=3, lexicon_version=1),
        hits=[VectorHit("cat", 0.0), VectorHit("blue", 0.2)],
    )
    index._categories = {"cat": "base", "blue": "style"}
    service = _service(lexicon_db, index)

    assert [tag.id for tag in service.search_tags("kitten")] == ["cat", "blue"]
    style_only = service.search_tags("kitten", category="style")
    assert [tag.id for tag in style_only] == ["blue"]
    assert index.searches[-1] == ("kitten", 18, "style")


def test_keyword_matching_supports_english_tokens_zh_and_aliases(
    lexicon_db: Database,
) -> None:
    tags = [
        _tag("long_hair", category="hair", en="long hair", zh="长发"),
        _tag("silver_hair", category="hair", en="silver hair", zh="银发", aliases=["银丝"]),
        _tag("red_dress", category="clothing", en="red dress", zh="红裙"),
    ]
    _insert_tags(lexicon_db, tags)
    service = _service(lexicon_db, None)

    assert service.search_tags("long hair girl")[0].id == "long_hair"
    assert [tag.id for tag in service.search_tags("长发的女孩")] == ["long_hair"]
    assert [tag.id for tag in service.search_tags("银丝")] == ["silver_hair"]
    assert [tag.id for tag in service.search_tags("红裙")] == ["red_dress"]
    assert service.search_tags("红裙", category="hair") == []
    assert service.search_tags("红裙", limit=0) == []
    assert len(service.search_tags("hair", limit=1)) == 1


def test_version_mismatch_falls_back_to_keyword_without_embedding(
    lexicon_db: Database, caplog: pytest.LogCaptureFixture
) -> None:
    _insert_tags(lexicon_db, [_tag("cat", en="cat", zh="猫")])
    index = FakeIndex(
        meta=IndexMeta(model="test-embedding", dimensions=3, lexicon_version=1),
    )
    service = _service(lexicon_db, index)
    _set_version(lexicon_db, 2)
    caplog.set_level(logging.INFO, logger="drawrtai")

    results = service.search_tags("a cat")

    assert [tag.id for tag in results] == ["cat"]
    assert index.searches == []
    messages = [record.getMessage() for record in caplog.records if record.name == "drawrtai"]
    assert any("degraded=True" in message and "version_mismatch" in message for message in messages)


@pytest.mark.parametrize(
    "meta",
    [
        IndexMeta(model="test-embedding", dimensions=3, lexicon_version=1, dirty=True),
        IndexMeta(model="other-model", dimensions=3, lexicon_version=1),
        IndexMeta(model="test-embedding", dimensions=4, lexicon_version=1),
    ],
)
def test_dirty_model_or_dimension_mismatch_falls_back_to_keyword(
    lexicon_db: Database, meta: IndexMeta
) -> None:
    _insert_tags(lexicon_db, [_tag("cat", en="cat", zh="猫")])
    index = FakeIndex(meta=meta)
    service = _service(lexicon_db, index)

    assert [tag.id for tag in service.search_tags("a cat")] == ["cat"]
    assert index.searches == []


def test_missing_meta_is_degraded_but_keyword_still_works(lexicon_db: Database) -> None:
    _insert_tags(lexicon_db, [_tag("cat", en="cat", zh="猫")])
    index = FakeIndex(meta=None)
    service = _service(lexicon_db, index)

    assert [tag.id for tag in service.search_tags("a cat")] == ["cat"]
    assert index.searches == []


def test_embedding_failure_falls_back_to_keyword(
    lexicon_db: Database, caplog: pytest.LogCaptureFixture
) -> None:
    _insert_tags(lexicon_db, [_tag("cat", en="cat", zh="猫")])
    index = FakeIndex(
        meta=IndexMeta(model="test-embedding", dimensions=3, lexicon_version=1)
    )
    index.search_error = EmbeddingUnavailable(REASON_TIMEOUT, "ReadTimeout")
    service = _service(lexicon_db, index)
    caplog.set_level(logging.INFO, logger="drawrtai")

    results = service.search_tags("a cat")

    assert [tag.id for tag in results] == ["cat"]
    messages = [record.getMessage() for record in caplog.records if record.name == "drawrtai"]
    assert any(
        "degraded=True" in message and "reason=timeout" in message for message in messages
    )


def test_no_embedding_key_is_keyword_only(lexicon_db: Database) -> None:
    _insert_tags(lexicon_db, [_tag("cat", en="cat", zh="猫")])
    service = _service(lexicon_db, None)

    assert [tag.id for tag in service.search_tags("a cat")] == ["cat"]
    assert service.search_tags("kitten") == []


def test_log_contains_only_counts_ids_timing_and_degradation(
    lexicon_db: Database, caplog: pytest.LogCaptureFixture
) -> None:
    _insert_tags(
        lexicon_db,
        [_tag("tag_abc", en="Sensitive English Phrase", zh="私密中文释义")],
    )
    index = FakeIndex(
        meta=IndexMeta(model="test-embedding", dimensions=3, lexicon_version=1)
    )
    service = _service(lexicon_db, index)
    caplog.set_level(logging.INFO, logger="drawrtai")

    results = service.search_tags("Sensitive English Phrase please", limit=6)

    assert [tag.id for tag in results] == ["tag_abc"]
    messages = [
        record.getMessage()
        for record in caplog.records
        if record.name == "drawrtai" and "rag retrieval" in record.getMessage()
    ]
    assert len(messages) == 1
    message = messages[0]
    assert "top_k=6" in message
    assert "hits=1" in message
    assert "ids=['tag_abc']" in message
    assert "elapsed_ms=" in message
    assert "degraded=False" in message
    assert "Sensitive English Phrase" not in message
    assert "please" not in message
    assert "私密中文释义" not in message


def test_startup_missing_index_rebuilds_in_background_without_blocking(
    lexicon_db: Database,
) -> None:
    _insert_tags(lexicon_db, [_tag("cat", en="cat", zh="猫")])
    index = FakeIndex(meta=None)
    entered = threading.Event()
    release = threading.Event()
    index.gate = (entered, release)
    service = _service(lexicon_db, index)
    try:
        service.start()
        assert entered.wait(timeout=2.0)
        # 重建还卡着时，检索必须仍可用并退关键词。
        assert [tag.id for tag in service.search_tags("a cat")] == ["cat"]
        release.set()
        wait_until(lambda: index.meta is not None and index.meta.lexicon_version == 1)
        assert index.rebuilt == [(["cat"], 1, "test-embedding")]
    finally:
        release.set()
        service.stop()
    assert index.closed is True


def test_startup_validates_version_and_schedule_syncs_incrementally(
    lexicon_db: Database,
) -> None:
    cat = _tag("cat", en="cat", zh="猫")
    _insert_tags(lexicon_db, [cat])
    index = FakeIndex(
        meta=IndexMeta(model="test-embedding", dimensions=3, lexicon_version=1)
    )
    service = _service(lexicon_db, index)
    service.start()
    try:
        assert index.rebuilt == []

        updated = _tag("cat", en="cat", zh="新释义")
        _insert_tags(lexicon_db, [updated], version=2)
        service.schedule_upsert("cat")
        wait_until(lambda: index.upserted == ["cat"] and index.meta.lexicon_version == 2)

        with lexicon_db.session_factory() as session:
            row = session.scalars(select(LexiconTagRow)).one()
            row.deleted_at = datetime.now(UTC).replace(tzinfo=None)
            meta = session.get(LexiconMeta, 1)
            assert meta is not None
            meta.version = 3
            session.commit()
        service.schedule_delete("cat")
        wait_until(lambda: index.deleted == ["cat"] and index.meta.lexicon_version == 3)
    finally:
        service.stop()


def test_unknown_external_version_gap_triggers_full_rebuild(lexicon_db: Database) -> None:
    _insert_tags(lexicon_db, [_tag("cat", en="cat", zh="猫")])
    index = FakeIndex(
        meta=IndexMeta(model="test-embedding", dimensions=3, lexicon_version=1)
    )
    service = _service(lexicon_db, index)
    service.start()
    try:
        _set_version(lexicon_db, 5)
        service.schedule_upsert("cat")
        wait_until(lambda: index.meta is not None and index.meta.lexicon_version == 5)
        assert index.rebuilt and index.rebuilt[0][1] == 5
    finally:
        service.stop()


def test_sync_failure_marks_the_index_dirty(lexicon_db: Database) -> None:
    _insert_tags(lexicon_db, [_tag("cat", en="cat", zh="猫")])
    index = FakeIndex(
        meta=IndexMeta(model="test-embedding", dimensions=3, lexicon_version=1)
    )
    index.upsert_error = RuntimeError("boom")
    service = _service(lexicon_db, index)
    service.start()
    try:
        _insert_tags(lexicon_db, [_tag("cat", en="cat", zh="新")], version=2)
        service.schedule_upsert("cat")
        wait_until(lambda: index.meta is not None and index.meta.dirty is True)
        assert index.meta.lexicon_version == 1
    finally:
        service.stop()

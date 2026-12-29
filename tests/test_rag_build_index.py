"""`scripts/lexicon/build_index.py`（#106）：手动全量重建与构建失败。"""

from __future__ import annotations

import shutil
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path

from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.engine import build_engine
from app.db.models import LexiconMeta
from app.db.models import LexiconTag as LexiconTagRow
from app.services.rag_adapter import LanceTagIndex, OpenAICompatibleEmbeddings
from app.services.rag_types import IndexMeta
from scripts.lexicon import build_index
from tests.fake_llm import fake_embedding


class FakeProvider:
    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        self.calls.append(list(texts))
        return [fake_embedding(text) for text in texts]


def _insert_cat(settings: Settings, *, version: int = 1) -> None:
    engine = build_engine(settings)
    try:
        with Session(engine) as session:
            session.add(LexiconMeta(id=1, version=version))
            session.add(
                LexiconTagRow(
                    id="cat",
                    category="base",
                    en="cat",
                    zh="猫",
                    aliases_zh=[],
                    created_by_nickname="seed",
                    updated_by_nickname="seed",
                )
            )
            session.commit()
    finally:
        engine.dispose()


def _rag_settings(settings: Settings, tmp_path: Path) -> Settings:
    return replace(
        settings,
        # 手动脚本不依赖 RAG 开关；即使关闭也允许重建派生缓存。
        rag_enabled=False,
        embedding_key="test-embedding-key",
        embedding_model="test-embedding",
        lancedb_path=tmp_path / "lancedb",
    )


def test_build_index_script_creates_a_usable_index(
    settings: Settings, tmp_path: Path
) -> None:
    _insert_cat(settings)
    rag = _rag_settings(settings, tmp_path)
    provider = FakeProvider()

    assert build_index.main([], settings=rag, embedding_provider=provider) == 0

    index = LanceTagIndex(rag.effective_lancedb_path(), OpenAICompatibleEmbeddings(provider))
    try:
        assert index.read_meta() == IndexMeta(
            model="test-embedding", dimensions=3, lexicon_version=1, dirty=False
        )
        assert [hit.tag_id for hit in index.search("kitten", limit=5)] == ["cat"]
    finally:
        index.close()


def test_build_index_script_rebuilds_after_the_cache_is_deleted(
    settings: Settings, tmp_path: Path
) -> None:
    _insert_cat(settings)
    rag = _rag_settings(settings, tmp_path)
    provider = FakeProvider()
    assert build_index.main([], settings=rag, embedding_provider=provider) == 0

    shutil.rmtree(rag.effective_lancedb_path())
    assert build_index.main([], settings=rag, embedding_provider=provider) == 0

    index = LanceTagIndex(rag.effective_lancedb_path(), OpenAICompatibleEmbeddings(provider))
    try:
        meta = index.read_meta()
        assert meta is not None and meta.lexicon_version == 1 and meta.dirty is False
        assert [hit.tag_id for hit in index.search("kitten", limit=5)] == ["cat"]
    finally:
        index.close()


def test_build_index_script_requires_an_embedding_key(
    settings: Settings, tmp_path: Path
) -> None:
    _insert_cat(settings)
    rag = replace(
        _rag_settings(settings, tmp_path),
        embedding_key=None,
        prompt_key=None,
    )

    assert build_index.main([], settings=rag) == 1
    assert not rag.effective_lancedb_path().exists()


def test_build_index_script_handles_an_empty_lexicon(
    settings: Settings, tmp_path: Path
) -> None:
    rag = _rag_settings(settings, tmp_path)

    assert build_index.main([], settings=rag, embedding_provider=FakeProvider()) == 0

    index = LanceTagIndex(rag.effective_lancedb_path(), OpenAICompatibleEmbeddings(FakeProvider()))
    try:
        meta = index.read_meta()
        assert meta is not None
        assert meta.dimensions == 0 and meta.lexicon_version == 0 and meta.dirty is False
        assert index.has_table() is False
    finally:
        index.close()

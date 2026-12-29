"""LangChain / LanceDB 索引适配器（#106）：临时目录 + 确定性假 embedding，不依赖外网。"""

from __future__ import annotations

import shutil
from collections.abc import Sequence
from pathlib import Path

import pytest
from langchain_core.embeddings import Embeddings

from app.services.lexicon import LexiconTagItem
from app.services.rag_adapter import LanceTagIndex, OpenAICompatibleEmbeddings
from app.services.rag_types import IndexMeta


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


#: 关键词 → 3 维方向；同一个方向的不同词（cat / 猫 / kitten）用来模拟语义相近。
_DIRECTIONS: dict[str, list[float]] = {
    "cat": [1.0, 0.0, 0.0],
    "猫": [1.0, 0.0, 0.0],
    "kitten": [1.0, 0.0, 0.0],
    "dog": [0.0, 1.0, 0.0],
    "狗": [0.0, 1.0, 0.0],
    "puppy": [0.0, 1.0, 0.0],
    "style": [0.0, 0.0, 1.0],
    "画风": [0.0, 0.0, 1.0],
}


class KeywordEmbeddings(Embeddings):
    def __init__(self) -> None:
        self.queries: list[str] = []
        self.document_texts: list[str] = []

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        self.document_texts.extend(texts)
        return [self._embed(text) for text in texts]

    def embed_query(self, text: str) -> list[float]:
        self.queries.append(text)
        return self._embed(text)

    def _embed(self, text: str) -> list[float]:
        lowered = text.lower()
        vector = [0.0, 0.0, 0.0]
        for keyword, direction in _DIRECTIONS.items():
            if keyword in lowered:
                vector = [value + delta for value, delta in zip(vector, direction, strict=True)]
        if vector == [0.0, 0.0, 0.0]:
            # LanceDB 不接受零向量；没有关键词时给一个极小但非零的兜底方向。
            return [0.01, 0.01, 0.01]
        return vector


class FakeProvider:
    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        self.calls.append(list(texts))
        return [[float(len(text)), float(index)] for index, text in enumerate(texts)]


def test_langchain_embeddings_adapter_uses_the_injected_provider() -> None:
    provider = FakeProvider()
    embeddings = OpenAICompatibleEmbeddings(provider)

    assert embeddings.embed_documents(["aa", "bbb"]) == [[2.0, 0.0], [3.0, 1.0]]
    assert embeddings.embed_query("cccc") == [4.0, 0.0]
    assert provider.calls == [["aa", "bbb"], ["cccc"]]


def test_rebuild_writes_meta_and_vector_search_supports_category_filter(
    tmp_path: Path,
) -> None:
    embeddings = KeywordEmbeddings()
    index = LanceTagIndex(tmp_path / "lancedb", embeddings)
    tags = [
        _tag("cat", en="cat", zh="猫"),
        _tag("anime_style", category="style", en="anime style", zh="动漫风格", aliases=["画风"]),
    ]
    try:
        meta = index.rebuild(tags, model="text-embedding-v4", version=7)

        assert meta == IndexMeta(
            model="text-embedding-v4", dimensions=3, lexicon_version=7, dirty=False
        )
        assert index.read_meta() == meta
        assert index.has_table() is True
        assert index.vector_dimensions() == 3

        hits = index.search("kitten", limit=10)
        assert [hit.tag_id for hit in hits] == ["cat", "anime_style"]
        assert hits[0].distance == pytest.approx(1.0, abs=1e-4)

        style_hits = index.search("kitten", limit=10, category="style")
        assert [hit.tag_id for hit in style_hits] == ["anime_style"]
        base_hits = index.search("kitten", limit=10, category="base")
        assert [hit.tag_id for hit in base_hits] == ["cat"]

        # 别名也进 embedding 文本：查询方向来自“画风”。
        alias_hits = index.search("画风", limit=10)
        assert alias_hits[0].tag_id == "anime_style"
        assert embeddings.queries == ["kitten", "kitten", "kitten", "画风"]
    finally:
        index.close()


def test_upsert_replaces_duplicate_id_and_delete_removes_the_tag(
    tmp_path: Path,
) -> None:
    embeddings = KeywordEmbeddings()
    index = LanceTagIndex(tmp_path / "lancedb", embeddings)
    cat = _tag("cat", en="cat", zh="猫")
    style = _tag("anime_style", category="style", en="anime style", zh="动漫风格")
    try:
        index.rebuild([cat, style], model="m", version=1)

        index.upsert([_tag("cat", en="cat", zh="猫咪", aliases=["小猫"])])
        hits = index.search("kitten", limit=100)
        assert [hit.tag_id for hit in hits].count("cat") == 1
        assert "anime_style" in [hit.tag_id for hit in hits]

        index.upsert([_tag("dog", en="dog", zh="狗")])
        dog_hits = index.search("puppy", limit=100)
        assert dog_hits[0].tag_id == "dog"

        index.delete(["cat"])
        remaining = [hit.tag_id for hit in index.search("kitten", limit=100)]
        assert "cat" not in remaining
        assert "dog" in remaining
        assert "anime_style" in remaining
    finally:
        index.close()


def test_rebuild_with_empty_lexicon_removes_the_vector_table(tmp_path: Path) -> None:
    embeddings = KeywordEmbeddings()
    index = LanceTagIndex(tmp_path / "lancedb", embeddings)
    try:
        index.rebuild([_tag("cat", en="cat", zh="猫")], model="m", version=1)
        meta = index.rebuild([], model="m", version=2)

        assert meta == IndexMeta(model="m", dimensions=0, lexicon_version=2, dirty=False)
        assert index.has_table() is False
        assert index.vector_dimensions() == 0
        assert index.search("kitten", limit=5) == []
    finally:
        index.close()


def test_missing_index_can_be_deleted_and_rebuilt(tmp_path: Path) -> None:
    embeddings = KeywordEmbeddings()
    path = tmp_path / "lancedb"
    index = LanceTagIndex(path, embeddings)
    try:
        assert index.read_meta() is None
        assert index.has_table() is False
        assert index.search("kitten", limit=5) == []
        index.rebuild([_tag("cat", en="cat", zh="猫")], model="m", version=1)
    finally:
        index.close()

    shutil.rmtree(path)
    rebuilt = LanceTagIndex(path, embeddings)
    try:
        assert rebuilt.read_meta() is None
        meta = rebuilt.rebuild([_tag("dog", en="dog", zh="狗")], model="m", version=5)
        assert meta.lexicon_version == 5
        assert [hit.tag_id for hit in rebuilt.search("puppy", limit=5)] == ["dog"]
    finally:
        rebuilt.close()


def test_mark_dirty_preserves_model_dimensions_and_version(tmp_path: Path) -> None:
    index = LanceTagIndex(tmp_path / "lancedb", KeywordEmbeddings())
    try:
        index.rebuild([_tag("cat", en="cat", zh="猫")], model="m", version=3)
        index.mark_dirty("m")

        assert index.read_meta() == IndexMeta(
            model="m", dimensions=3, lexicon_version=3, dirty=True
        )
    finally:
        index.close()

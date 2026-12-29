"""LangChain / LanceDB 索引适配器（#106，ADR-0009 §4 决定 20、23）。

LangChain 只在适配器内部出现：`Embeddings` 适配 + `langchain-lancedb` 的相似度检索。
写入、元数据、删除与刷新用薄封装直接操作 LanceDB（spike 结论：集成包没有 upsert、
没有刷新公开 API、也没有索引元数据；增量更新用 delete + add，避开 Windows 上
`merge_insert` 的临时目录坑）。
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import timedelta
from pathlib import Path
from typing import Any

import lancedb
from langchain_core.embeddings import Embeddings
from langchain_lancedb import LanceDB  # type: ignore[import-untyped]

from app.services.lexicon import LexiconTagItem
from app.services.rag_embedding import (
    REASON_BAD_RESPONSE,
    EmbeddingProvider,
    EmbeddingUnavailable,
)
from app.services.rag_types import IndexMeta, VectorHit

TABLE_NAME = "lexicon_tags"
META_TABLE_NAME = "index_meta"


class OpenAICompatibleEmbeddings(Embeddings):
    """把项目内的 `EmbeddingProvider` 适配成 LangChain `Embeddings` 抽象。"""

    def __init__(self, provider: EmbeddingProvider) -> None:
        self._provider = provider

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return self._provider.embed(texts)

    def embed_query(self, text: str) -> list[float]:
        vectors = self._provider.embed([text])
        if len(vectors) != 1:
            raise EmbeddingUnavailable(REASON_BAD_RESPONSE, "embedding count")
        return vectors[0]


class LanceTagIndex:
    """`lexicon_tags` 向量表 + 单行 `index_meta` 元数据表的薄封装。"""

    def __init__(self, path: Path, embeddings: Embeddings) -> None:
        self._path = path
        self._embeddings = embeddings
        path.mkdir(parents=True, exist_ok=True)
        # spike：长期读连接要 read_consistency_interval=0，外部进程写入后也能立即看到新行。
        self._db = lancedb.connect(
            str(path), read_consistency_interval=timedelta(0)
        )
        self._closed = False

    def close(self) -> None:
        if self._closed:
            return
        self._db.close()
        self._closed = True

    # ---- 元数据 -----------------------------------------------------------
    def read_meta(self) -> IndexMeta | None:
        if not self._has_named_table(META_TABLE_NAME):
            return None
        try:
            table = self._db.open_table(META_TABLE_NAME)
            rows: list[Any] = table.to_arrow().to_pylist()
            if not rows or not isinstance(rows[0], dict):
                return None
            row: dict[str, Any] = rows[0]
            return IndexMeta(
                model=str(row["model"]),
                dimensions=int(row["dimensions"]),
                lexicon_version=int(row["lexicon_version"]),
                dirty=bool(row.get("dirty", False)),
            )
        except (KeyError, TypeError, ValueError):
            return None

    def write_meta(self, meta: IndexMeta) -> None:
        row: dict[str, Any] = {
            "model": meta.model,
            "dimensions": int(meta.dimensions),
            "lexicon_version": int(meta.lexicon_version),
            "dirty": bool(meta.dirty),
        }
        # 元数据只有一行：overwrite 是全量重建；spike 已实测该非 merge 写入可用。
        self._db.create_table(META_TABLE_NAME, data=[row], mode="overwrite")

    def mark_dirty(self, model: str) -> None:
        meta = self.read_meta()
        if meta is None:
            meta = IndexMeta(
                model=model, dimensions=0, lexicon_version=-1, dirty=True
            )
        else:
            meta = IndexMeta(
                model=meta.model,
                dimensions=meta.dimensions,
                lexicon_version=meta.lexicon_version,
                dirty=True,
            )
        self.write_meta(meta)

    # ---- 表与写入 ---------------------------------------------------------
    def has_table(self) -> bool:
        return self._has_named_table(TABLE_NAME)

    def vector_dimensions(self) -> int:
        if not self.has_table():
            return 0
        field = self._db.open_table(TABLE_NAME).schema.field("vector")
        size = getattr(field.type, "list_size", None)
        return int(size) if isinstance(size, int) else 0

    def rebuild(
        self, tags: Sequence[LexiconTagItem], *, model: str, version: int
    ) -> IndexMeta:
        if not tags:
            if self._has_named_table(TABLE_NAME):
                self._db.drop_table(TABLE_NAME)
            meta = IndexMeta(
                model=model, dimensions=0, lexicon_version=version, dirty=False
            )
            self.write_meta(meta)
            return meta

        vectors = self._embed_tags(tags)
        rows = _rows(tags, vectors)
        # 全量重建用 overwrite，避免 merge_insert 在 Windows 默认 TEMP 下的 os error 5。
        self._db.create_table(TABLE_NAME, data=rows, mode="overwrite")
        meta = IndexMeta(
            model=model,
            dimensions=len(vectors[0]),
            lexicon_version=version,
            dirty=False,
        )
        self.write_meta(meta)
        return meta

    def upsert(self, tags: Sequence[LexiconTagItem]) -> None:
        if not tags:
            return
        vectors = self._embed_tags(tags)
        rows = _rows(tags, vectors)
        if not self.has_table():
            self._db.create_table(TABLE_NAME, data=rows)
            return
        table = self._db.open_table(TABLE_NAME)
        # 集成包没有 upsert；增量更新 = delete + add（不是跨表原子事务，失败由上层标脏）。
        table.delete(_id_filter([tag.id for tag in tags]))
        table.add(rows)

    def delete(self, ids: Sequence[str]) -> None:
        if not ids or not self.has_table():
            return
        table = self._db.open_table(TABLE_NAME)
        table.delete(_id_filter(ids))

    # ---- 检索 -------------------------------------------------------------
    def search(
        self, query: str, *, limit: int, category: str | None = None
    ) -> list[VectorHit]:
        if limit <= 0 or not self.has_table():
            return []
        if category is None:
            # spike：集成包的 `_table` 缓存不刷新；每次新建实例，避免读到旧快照。
            store = LanceDB(
                embedding_function=self._embeddings,
                uri=str(self._path),
                table_name=TABLE_NAME,
            )
            pairs = store.similarity_search_with_score(query, k=limit)
            hits: list[VectorHit] = []
            for document, distance in pairs:
                tag_id = document.metadata.get("id")
                if isinstance(tag_id, str):
                    hits.append(VectorHit(tag_id=tag_id, distance=float(distance)))
            return hits

        # 集成包没有 category 过滤：直接用同一张表的 category 列做 where。
        vector = self._embeddings.embed_query(query)
        escaped = category.replace("'", "''")
        table = self._db.open_table(TABLE_NAME)
        rows = (
            table.search(vector)
            .where(f"category = '{escaped}'")
            .limit(limit)
            .to_list()
        )
        hits = []
        for row in rows:
            tag_id = row.get("id")
            if isinstance(tag_id, str):
                hits.append(
                    VectorHit(
                        tag_id=tag_id,
                        distance=float(row.get("_distance", 0.0)),
                    )
                )
        return hits

    # ---- 内部 -------------------------------------------------------------
    def _has_named_table(self, name: str) -> bool:
        return name in self._db.list_tables()

    def _embed_tags(self, tags: Sequence[LexiconTagItem]) -> list[list[float]]:
        texts = [_embedding_text(tag) for tag in tags]
        vectors = self._embeddings.embed_documents(texts)
        if len(vectors) != len(tags):
            raise ValueError("embedding count mismatch")
        dimensions = {len(vector) for vector in vectors}
        if not vectors or any(not vector for vector in vectors) or len(dimensions) != 1:
            raise ValueError("embedding dimensions invalid")
        return vectors


def _embedding_text(tag: LexiconTagItem) -> str:
    parts = [tag.en, tag.zh, *tag.aliases_zh]
    return " ".join(part for part in parts if part)


def _rows(
    tags: Sequence[LexiconTagItem], vectors: Sequence[Sequence[float]]
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for tag, vector in zip(tags, vectors, strict=True):
        metadata = {
            "id": tag.id,
            "category": tag.category,
            "en": tag.en,
            "zh": tag.zh,
            "aliases_zh": list(tag.aliases_zh),
        }
        rows.append(
            {
                "id": tag.id,
                "vector": [float(value) for value in vector],
                "text": _embedding_text(tag),
                "metadata": json.dumps(metadata, ensure_ascii=False),
                "category": tag.category,
            }
        )
    return rows


def _id_filter(ids: Sequence[str]) -> str:
    escaped = ", ".join("'" + tag_id.replace("'", "''") + "'" for tag_id in ids)
    return f"id IN ({escaped})"

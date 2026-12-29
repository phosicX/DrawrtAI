"""检索层内部类型与协议（#106）。

这里没有 LangChain / LanceDB 类型：现有服务层只依赖这些领域类型与协议。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

from app.services.lexicon import LexiconTagItem


@dataclass(frozen=True, slots=True)
class IndexMeta:
    """向量索引的派生元数据（#106）：模型、维度与词库版本。"""

    model: str
    dimensions: int
    lexicon_version: int
    dirty: bool = False


@dataclass(frozen=True, slots=True)
class VectorHit:
    """向量召回的一条命中；`distance` 越小越相近。"""

    tag_id: str
    distance: float


class TagRetriever(Protocol):
    """生成主链路依赖的内部检索接口（#107 可直接注入 fake）。"""

    def search_tags(
        self,
        query: str,
        *,
        category: str | None = None,
        limit: int = 6,
    ) -> list[LexiconTagItem]: ...


class TagIndex(Protocol):
    """向量索引适配器协议；真实实现藏在 LangChain/LanceDB 适配器里，测试可注入假实现。"""

    def read_meta(self) -> IndexMeta | None: ...

    def write_meta(self, meta: IndexMeta) -> None: ...

    def mark_dirty(self, model: str) -> None: ...

    def has_table(self) -> bool: ...

    def vector_dimensions(self) -> int: ...

    def rebuild(
        self, tags: Sequence[LexiconTagItem], *, model: str, version: int
    ) -> IndexMeta: ...

    def delete(self, ids: Sequence[str]) -> None: ...

    def upsert(self, tags: Sequence[LexiconTagItem]) -> None: ...

    def search(
        self, query: str, *, limit: int, category: str | None = None
    ) -> list[VectorHit]: ...

    def close(self) -> None: ...

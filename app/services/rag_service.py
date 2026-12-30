"""进程内混合检索服务（#106，ADR-0009 §4 决定 17、21–23）。

检索接口只吐领域词条；这里负责：
- 向量召回（来自适配器）+ 关键词 / 中英别名匹配，合并去重后取 top-k（默认 6）；
- 每次检索前校验索引元数据 / 词库版本，不匹配或任一步失败 → 纯关键词兜底；
- 启动时索引缺失 / 不匹配 / 过期 → 后台线程全量重建（不阻塞启动）；
- 管理员写入后的后台增量 upsert / delete，失败标脏；
- 日志只记条数 / 词条 id / top_k / 耗时 / 是否降级，绝不记 query 原文或词条全文。
"""

from __future__ import annotations

import logging
import re
import threading
import time
from collections.abc import Sequence
from dataclasses import dataclass

from app.services.lexicon import LexiconReader, LexiconTagItem
from app.services.rag_embedding import EmbeddingUnavailable
from app.services.rag_types import IndexMeta, TagIndex, VectorHit

logger = logging.getLogger("drawrtai")

DEFAULT_TOP_K = 6
#: 关键词命中的基础分：整段英文 / 中文 / 别名在 query 里出现时给到的最强信号。
_PHRASE_SCORE = 6.0
_ALIAS_PHRASE_SCORE = 5.0
#: 向量得分权重：距离 0 时给 2.0，足以让向量结果进入结果，但压不过精确关键词命中。
_VECTOR_WEIGHT = 2.0
#: 向量召回的候选数：给合并去重留余量，最终仍只返回 top-k。
_VECTOR_RECALL_MIN = 12

_ASCII_TOKEN = re.compile(r"[a-z0-9]+")
_CJK_RUN = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]+")


@dataclass(frozen=True, slots=True)
class _QueryTerms:
    lower: str
    en_tokens: tuple[str, ...]
    en_set: frozenset[str]
    cjk_bigrams: frozenset[str]


def _ascii_tokens(text: str) -> tuple[str, ...]:
    return tuple(_ASCII_TOKEN.findall(text.lower()))


def _cjk_bigrams(text: str) -> frozenset[str]:
    grams: set[str] = set()
    for run in _CJK_RUN.findall(text):
        if len(run) == 1:
            grams.add(run)
        else:
            grams.update(run[index : index + 2] for index in range(len(run) - 1))
    return frozenset(grams)


def _query_terms(query: str) -> _QueryTerms:
    lower = query.lower()
    en_tokens = _ascii_tokens(lower)
    return _QueryTerms(
        lower=lower,
        en_tokens=en_tokens,
        en_set=frozenset(en_tokens),
        cjk_bigrams=_cjk_bigrams(lower),
    )


def _contains_sequence(haystack: tuple[str, ...], needle: tuple[str, ...]) -> bool:
    if not needle or len(needle) > len(haystack):
        return False
    width = len(needle)
    return any(
        haystack[start : start + width] == needle
        for start in range(len(haystack) - width + 1)
    )


def _english_score(tag_en: str, query: _QueryTerms) -> float:
    tag_tokens = _ascii_tokens(tag_en)
    if not tag_tokens:
        return 0.0
    if _contains_sequence(query.en_tokens, tag_tokens):
        return _PHRASE_SCORE
    overlap = len(set(tag_tokens) & query.en_set)
    return min(_PHRASE_SCORE, 2.0 * overlap)


def _chinese_score(value: str, query: _QueryTerms) -> float:
    lower = value.lower()
    if not lower:
        return 0.0
    if lower in query.lower:
        return _PHRASE_SCORE
    shared = len(_cjk_bigrams(lower) & query.cjk_bigrams)
    return min(_PHRASE_SCORE, float(shared))


def _alias_score(aliases: Sequence[str], query: _QueryTerms) -> float:
    best = 0.0
    for alias in aliases:
        lower = alias.lower()
        if not lower:
            continue
        if lower in query.lower:
            score = _ALIAS_PHRASE_SCORE
        else:
            shared = len(_cjk_bigrams(lower) & query.cjk_bigrams)
            score = min(_ALIAS_PHRASE_SCORE, 0.8 * shared)
        if score > best:
            best = score
    return best


def _keyword_score(tag: LexiconTagItem, query: _QueryTerms) -> float:
    return (
        _english_score(tag.en, query)
        + _chinese_score(tag.zh, query)
        + _alias_score(tag.aliases_zh, query)
    )


def _keyword_matches(
    tags: Sequence[LexiconTagItem], query: _QueryTerms, category: str | None
) -> list[tuple[LexiconTagItem, float]]:
    matches: list[tuple[LexiconTagItem, float]] = []
    for tag in tags:
        if category is not None and tag.category != category:
            continue
        score = _keyword_score(tag, query)
        if score > 0:
            matches.append((tag, score))
    matches.sort(key=lambda pair: (-pair[1], pair[0].id))
    return matches


def _vector_limit(limit: int) -> int:
    return max(limit * 3, _VECTOR_RECALL_MIN)


def _merge_results(
    keyword_matches: Sequence[tuple[LexiconTagItem, float]],
    vector_hits: Sequence[VectorHit],
    active: dict[str, LexiconTagItem],
    category: str | None,
    limit: int,
) -> list[LexiconTagItem]:
    combined: dict[str, float] = {}
    keyword_scores: dict[str, float] = {}
    for tag, score in keyword_matches:
        combined[tag.id] = combined.get(tag.id, 0.0) + score
        keyword_scores[tag.id] = keyword_scores.get(tag.id, 0.0) + score

    best_vector: dict[str, float] = {}
    for hit in vector_hits:
        vector_tag = active.get(hit.tag_id)
        if vector_tag is None:
            continue
        if category is not None and vector_tag.category != category:
            continue
        previous = best_vector.get(hit.tag_id)
        if previous is None or hit.distance < previous:
            best_vector[hit.tag_id] = hit.distance
    for tag_id, distance in best_vector.items():
        similarity = 1.0 / (1.0 + max(distance, 0.0))
        combined[tag_id] = combined.get(tag_id, 0.0) + _VECTOR_WEIGHT * similarity

    ranked = sorted(
        combined,
        key=lambda tag_id: (
            -combined[tag_id],
            -keyword_scores.get(tag_id, 0.0),
            tag_id,
        ),
    )
    return [active[tag_id] for tag_id in ranked[:limit] if tag_id in active]


def _failure_reason(exc: Exception) -> str:
    if isinstance(exc, EmbeddingUnavailable):
        return exc.reason
    return type(exc).__name__


class RagRetrievalService:
    """词库检索的进程内服务；同时实现 `LexiconIndexListener` 的增量通知接口。"""

    def __init__(
        self,
        lexicon: LexiconReader,
        *,
        index: TagIndex | None,
        model: str,
        enabled: bool = True,
    ) -> None:
        self._lexicon = lexicon
        self._index = index
        self._model = model
        self._enabled = enabled
        self._cond = threading.Condition()
        self._thread: threading.Thread | None = None
        self._stopping = False
        self._rebuild_requested = False
        self._pending_ids: set[str] = set()
        self._scheduled_count = 0

    # ---- 检索 -------------------------------------------------------------
    def search_tags(
        self,
        query: str,
        *,
        category: str | None = None,
        limit: int = DEFAULT_TOP_K,
    ) -> list[LexiconTagItem]:
        """混合检索：向量召回 + 关键词 / 中英别名匹配，失败退回关键词。"""

        if not self._enabled or limit <= 0 or not query.strip():
            return []

        started = time.perf_counter()
        try:
            listed = self._lexicon.list_tags()
        except Exception as exc:
            self._log_retrieval(
                limit=limit,
                results=[],
                started=started,
                degraded=True,
                mode="keyword",
                reason=f"lexicon_read_error:{type(exc).__name__}",
            )
            return []

        active = {tag.id: tag for tag in listed.tags}
        query_terms = _query_terms(query)
        keyword_matches = _keyword_matches(listed.tags, query_terms, category)

        vector_hits: list[VectorHit] = []
        degraded = False
        reason = ""
        mode = "keyword"
        if self._index is None:
            degraded = True
            reason = "embedding_unconfigured"
        else:
            status = self._validate_meta(listed.version)
            if status != "ok":
                degraded = True
                reason = status
            else:
                try:
                    vector_hits = self._index.search(
                        query, limit=_vector_limit(limit), category=category
                    )
                    mode = "hybrid"
                except Exception as exc:
                    degraded = True
                    reason = _failure_reason(exc)
                    vector_hits = []

        results = _merge_results(
            keyword_matches, vector_hits, active, category, limit
        )
        self._log_retrieval(
            limit=limit,
            results=results,
            started=started,
            degraded=degraded,
            mode=mode,
            reason=reason,
        )
        return results

    def _validate_meta(self, current_version: int) -> str:
        index = self._index
        if index is None:
            return "embedding_unconfigured"
        try:
            meta = index.read_meta()
            if meta is None:
                return "index_missing"
            if meta.dirty:
                return "index_dirty"
            if meta.model != self._model:
                return "model_mismatch"
            if index.has_table():
                if index.vector_dimensions() != meta.dimensions:
                    return "dimension_mismatch"
            elif meta.dimensions != 0:
                return "table_missing"
            if meta.lexicon_version != current_version:
                return "version_mismatch"
        except Exception as exc:
            return f"index_error:{type(exc).__name__}"
        return "ok"

    def _log_retrieval(
        self,
        *,
        limit: int,
        results: Sequence[LexiconTagItem],
        started: float,
        degraded: bool,
        mode: str,
        reason: str,
    ) -> None:
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        ids = [tag.id for tag in results]
        if degraded:
            logger.warning(
                "rag retrieval top_k=%d hits=%d ids=%s elapsed_ms=%.1f "
                "degraded=True mode=%s reason=%s",
                limit,
                len(results),
                ids,
                elapsed_ms,
                mode,
                reason,
            )
        else:
            logger.info(
                "rag retrieval top_k=%d hits=%d ids=%s elapsed_ms=%.1f "
                "degraded=False mode=%s",
                limit,
                len(results),
                ids,
                elapsed_ms,
                mode,
            )

    # ---- 索引生命周期 / 增量同步 -----------------------------------------
    def start(self) -> None:
        """启动后台索引线程并校验索引元数据；校验失败只排后台重建，不阻塞启动。"""

        if not self._enabled:
            return
        if self._thread is not None and self._thread.is_alive():
            return
        with self._cond:
            self._stopping = False
        if self._index is None:
            logger.info("rag retrieval keyword-only reason=embedding_unconfigured")
            return

        thread = threading.Thread(target=self._worker_loop, name="rag-index", daemon=True)
        self._thread = thread
        thread.start()
        try:
            listed = self._lexicon.list_tags()
            status = self._validate_meta(listed.version)
        except Exception as exc:
            logger.warning("rag index check failed reason=%s", type(exc).__name__)
            self._request_rebuild()
            return
        if status != "ok":
            logger.info("rag index rebuild scheduled reason=%s", status)
            self._request_rebuild()

    def stop(self) -> None:
        with self._cond:
            self._stopping = True
            self._cond.notify_all()
        thread = self._thread
        self._thread = None
        alive = False
        if thread is not None:
            thread.join(timeout=5.0)
            alive = thread.is_alive()
            if alive:
                logger.warning("rag index worker did not stop in time")
        if self._index is not None and not alive:
            try:
                self._index.close()
            except Exception as exc:
                logger.warning("rag index close failed reason=%s", type(exc).__name__)

    def schedule_upsert(self, tag_id: str) -> None:
        self._schedule(tag_id)

    def schedule_delete(self, tag_id: str) -> None:
        self._schedule(tag_id)

    def _schedule(self, tag_id: str) -> None:
        if not self._enabled or self._index is None:
            return
        with self._cond:
            if self._stopping:
                return
            self._pending_ids.add(tag_id)
            self._scheduled_count += 1
            self._cond.notify_all()

    def rebuild_index(self) -> IndexMeta | None:
        """同步全量重建（供显式脚本与测试）；失败返回 None 并标脏。"""

        if self._index is None:
            return None
        return self._rebuild()

    def _request_rebuild(self) -> None:
        with self._cond:
            self._rebuild_requested = True
            self._pending_ids.clear()
            self._scheduled_count = 0
            self._cond.notify_all()

    def _worker_loop(self) -> None:
        while True:
            with self._cond:
                while (
                    not self._stopping
                    and not self._rebuild_requested
                    and not self._pending_ids
                ):
                    self._cond.wait()
                if self._stopping:
                    return
                rebuild = self._rebuild_requested
                ids = set(self._pending_ids)
                notified_writes = self._scheduled_count
                self._rebuild_requested = False
                self._pending_ids.clear()
                self._scheduled_count = 0
            try:
                if rebuild:
                    self._rebuild()
                else:
                    self._incremental(ids, notified_writes)
            except Exception as exc:  # 线程兜底：任何同步异常都只能标脏，不能弄挂后台线程
                self._mark_dirty()
                logger.warning("rag index sync failed reason=%s", _failure_reason(exc))

    def _rebuild(self) -> IndexMeta | None:
        index = self._index
        if index is None:
            return None
        started = time.perf_counter()
        try:
            listed = self._lexicon.list_tags()
            meta = index.rebuild(
                listed.tags, model=self._model, version=listed.version
            )
        except Exception as exc:
            self._mark_dirty()
            logger.warning("rag index rebuild failed reason=%s", _failure_reason(exc))
            return None
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        logger.info(
            "rag index rebuilt entries=%d version=%d dimensions=%d elapsed_ms=%.1f",
            len(listed.tags),
            meta.lexicon_version,
            meta.dimensions,
            elapsed_ms,
        )
        return meta

    def _incremental(self, ids: set[str], notified_writes: int) -> None:
        index = self._index
        if index is None:
            return
        try:
            meta = index.read_meta()
            if meta is None:
                self._rebuild()
                return
            listed = self._lexicon.list_tags()
            if listed.version == meta.lexicon_version:
                return
            if meta.dirty or meta.model != self._model:
                self._rebuild()
                return
            delta = listed.version - meta.lexicon_version
            if delta <= 0 or delta != notified_writes:
                # 版本跳变不是本进程通知造成的：可能有外部脚本写入，全量重建更安全。
                self._rebuild()
                return

            active = {tag.id: tag for tag in listed.tags}
            sorted_ids = sorted(ids)
            upserts = [active[tag_id] for tag_id in sorted_ids if tag_id in active]
            deletes = [tag_id for tag_id in sorted_ids if tag_id not in active]
            if deletes:
                index.delete(deletes)
            if upserts:
                index.upsert(upserts)
            dimensions = index.vector_dimensions() if index.has_table() else 0
            index.write_meta(
                IndexMeta(
                    model=self._model,
                    dimensions=dimensions,
                    lexicon_version=listed.version,
                    dirty=False,
                )
            )
        except Exception as exc:
            self._mark_dirty()
            logger.warning("rag index sync failed reason=%s", _failure_reason(exc))

    def _mark_dirty(self) -> None:
        index = self._index
        if index is None:
            return
        try:
            index.mark_dirty(self._model)
        except Exception as exc:
            logger.warning(
                "rag index mark dirty failed reason=%s", _failure_reason(exc)
            )

"""检索层工厂（#106）：按配置装真实适配器，不可用时退回纯关键词服务。"""

from __future__ import annotations

import logging

from app.core.config import Settings
from app.services.lexicon import LexiconReader
from app.services.rag_service import RagRetrievalService

logger = logging.getLogger("drawrtai")


def build_retrieval_service(
    lexicon: LexiconReader, settings: Settings
) -> RagRetrievalService:
    return _assemble(
        lexicon,
        settings,
        enabled=settings.rag_enabled,
        allow_index_creation=True,
    )


def build_readonly_retrieval_service(
    lexicon: LexiconReader, settings: Settings
) -> RagRetrievalService:
    """MCP 等只读进程：遵守 RAG 开关，且索引目录不存在时不创建、不写盘。"""

    return _assemble(
        lexicon,
        settings,
        enabled=settings.rag_enabled,
        allow_index_creation=False,
    )


def _assemble(
    lexicon: LexiconReader,
    settings: Settings,
    *,
    enabled: bool,
    allow_index_creation: bool,
) -> RagRetrievalService:
    if not enabled:
        return RagRetrievalService(
            lexicon, index=None, model=settings.embedding_model, enabled=False
        )

    key = settings.effective_embedding_key()
    if not key:
        return RagRetrievalService(
            lexicon, index=None, model=settings.embedding_model, enabled=True
        )
    path = settings.effective_lancedb_path()
    if not allow_index_creation and not path.exists():
        return RagRetrievalService(
            lexicon, index=None, model=settings.embedding_model, enabled=True
        )

    try:
        # LangChain / LanceDB 只在适配器里导入；这里只负责装配与降级。
        from app.services.rag_adapter import LanceTagIndex, OpenAICompatibleEmbeddings
        from app.services.rag_embedding import EmbeddingClient

        client = EmbeddingClient(
            base_url=settings.effective_embedding_base_url(),
            key=key,
            model=settings.embedding_model,
            timeout_s=settings.embedding_timeout_s,
        )
        embeddings = OpenAICompatibleEmbeddings(client)
        index = LanceTagIndex(path, embeddings)
    except Exception as exc:
        logger.warning("rag retrieval keyword-only reason=%s", type(exc).__name__)
        return RagRetrievalService(
            lexicon, index=None, model=settings.embedding_model, enabled=True
        )
    return RagRetrievalService(
        lexicon, index=index, model=settings.embedding_model, enabled=True
    )

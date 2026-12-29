r"""手动全量重建词库向量索引（#106，ADR-0009 §4 决定 23）。

用法（在仓库根）：

    .\.venv\Scripts\python.exe scripts\lexicon\build_index.py

索引是派生缓存：删掉 `var/lancedb/` 后重跑即可。需要在 `.env` 里配置
`DRAWRTAI_EMBEDDING_KEY`（或回退的 `DRAWRTAI_PROMPT_KEY`）；不配置时脚本明确失败。
MCP 只读进程不调用本脚本；主应用启动时也会校验并异步重建缺失 / 过期索引。
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from app.core.config import Settings  # noqa: E402
from app.db.engine import Database, DatabaseStartupError  # noqa: E402
from app.services.lexicon import LexiconCatalog  # noqa: E402
from app.services.rag_embedding import EmbeddingClient, EmbeddingProvider  # noqa: E402


def main(
    argv: list[str] | None = None,
    *,
    settings: Settings | None = None,
    embedding_provider: EmbeddingProvider | None = None,
) -> int:
    parser = argparse.ArgumentParser(description="Rebuild the lexicon vector index")
    parser.parse_args(argv)
    resolved = settings or Settings.from_env()

    provider = embedding_provider
    if provider is None:
        key = resolved.effective_embedding_key()
        if not key:
            print(
                "lexicon build_index: 未配置 DRAWRTAI_EMBEDDING_KEY 或 DRAWRTAI_PROMPT_KEY",
                file=sys.stderr,
            )
            return 1
        provider = EmbeddingClient(
            base_url=resolved.effective_embedding_base_url(),
            key=key,
            model=resolved.embedding_model,
            timeout_s=resolved.embedding_timeout_s,
        )

    db = Database(resolved)
    try:
        try:
            db.start()
        except DatabaseStartupError as exc:
            print(f"lexicon build_index: {exc}", file=sys.stderr)
            return 1

        index = None
        service = None
        try:
            # LangChain / LanceDB 只在适配器里；脚本显式导入并同步重建。
            from app.services.rag_adapter import LanceTagIndex, OpenAICompatibleEmbeddings
            from app.services.rag_service import RagRetrievalService

            embeddings = OpenAICompatibleEmbeddings(provider)
            index = LanceTagIndex(resolved.effective_lancedb_path(), embeddings)
            service = RagRetrievalService(
                LexiconCatalog(db),
                index=index,
                model=resolved.embedding_model,
                enabled=True,
            )
            meta = service.rebuild_index()
        except Exception as exc:
            print(
                f"lexicon build_index: 索引初始化失败（{type(exc).__name__}）",
                file=sys.stderr,
            )
            return 1
        finally:
            if service is not None:
                service.stop()
            elif index is not None:
                index.close()

        if meta is None:
            print("lexicon build_index: 重建失败，索引已标脏", file=sys.stderr)
            return 1
        print(
            "lexicon build_index: 重建完成 "
            f"version={meta.lexicon_version} dimensions={meta.dimensions}"
        )
        return 0
    finally:
        db.stop()


if __name__ == "__main__":
    raise SystemExit(main())

"""检索层与运行时的接线（#106）：启动重建、管理员增量同步、降级不阻塞写入。"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any

import lancedb
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.engine import build_engine
from app.db.models import LexiconMeta
from app.db.models import LexiconTag as LexiconTagRow
from tests.helpers import make_client, promote_to_admin, wait_until


def _rag_settings(settings: Settings, tmp_path: Path, **overrides: Any) -> Settings:
    resolved = replace(
        settings,
        rag_enabled=True,
        embedding_key="test-embedding-key",
        lancedb_path=tmp_path / "lancedb",
    )
    if overrides:
        resolved = replace(resolved, **overrides)
    return resolved


def _insert_cat(settings: Settings, *, version: int = 1) -> None:
    engine = build_engine(settings)
    try:
        with Session(engine) as session:
            meta = session.get(LexiconMeta, 1)
            if meta is None:
                session.add(LexiconMeta(id=1, version=version))
            else:
                meta.version = version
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


def _index_meta(settings: Settings) -> dict[str, Any] | None:
    database = lancedb.connect(str(settings.effective_lancedb_path()))
    try:
        if "index_meta" not in database.list_tables():
            return None
        rows = database.open_table("index_meta").to_arrow().to_pylist()
        return dict(rows[0]) if rows else None
    finally:
        database.close()


def test_admin_write_syncs_index_and_vector_search_finds_the_tag(
    settings: Settings, tmp_path: Path
) -> None:
    rag = _rag_settings(settings, tmp_path)
    with make_client(rag) as client:
        promote_to_admin(client)
        created = client.post(
            "/api/lexicon/tags",
            json={"category": "base", "en": "cat", "zh": "猫"},
        )
        assert created.status_code == 201, created.text
        tag_id = created.json()["tag"]["id"]
        runtime = client.app.state.runtime

        wait_until(
            lambda: [tag.id for tag in runtime.retrieval.search_tags("kitten")]
            == [tag_id]
        )
        assert [tag.id for tag in runtime.retrieval.search_tags("a cat")] == [tag_id]


def test_soft_delete_removes_the_tag_from_the_index(
    settings: Settings, tmp_path: Path
) -> None:
    rag = _rag_settings(settings, tmp_path)
    with make_client(rag) as client:
        promote_to_admin(client)
        tag_id = client.post(
            "/api/lexicon/tags",
            json={"category": "base", "en": "cat", "zh": "猫"},
        ).json()["tag"]["id"]
        runtime = client.app.state.runtime
        wait_until(
            lambda: [tag.id for tag in runtime.retrieval.search_tags("kitten")]
            == [tag_id]
        )

        deleted = client.delete(f"/api/lexicon/tags/{tag_id}")

        assert deleted.status_code == 204, deleted.text
        wait_until(
            lambda: (_index_meta(rag) or {}).get("lexicon_version") == 2
            and (_index_meta(rag) or {}).get("dirty") is False
        )
        assert runtime.retrieval.search_tags("kitten") == []
        assert runtime.retrieval.search_tags("a cat") == []


def test_startup_rebuilds_a_missing_index_from_the_database(
    settings: Settings, tmp_path: Path
) -> None:
    _insert_cat(settings)
    rag = _rag_settings(settings, tmp_path)
    with make_client(rag) as client:
        runtime = client.app.state.runtime

        wait_until(
            lambda: [tag.id for tag in runtime.retrieval.search_tags("kitten")] == ["cat"]
        )
        assert [tag.id for tag in runtime.retrieval.search_tags("猫")] == ["cat"]


def test_rag_disabled_returns_no_results(settings: Settings) -> None:
    with make_client(settings) as client:
        runtime = client.app.state.runtime
        assert runtime.retrieval.search_tags("cat") == []


def test_missing_embedding_key_uses_keyword_only(
    settings: Settings, tmp_path: Path
) -> None:
    rag = _rag_settings(settings, tmp_path, embedding_key=None, prompt_key=None)
    with make_client(rag) as client:
        promote_to_admin(client)
        created = client.post(
            "/api/lexicon/tags",
            json={"category": "base", "en": "cat", "zh": "猫"},
        )
        assert created.status_code == 201, created.text
        runtime = client.app.state.runtime

        assert [tag.id for tag in runtime.retrieval.search_tags("a cat")] == ["cat"]
        assert runtime.retrieval.search_tags("kitten") == []


def test_embedding_outage_does_not_block_admin_writes(
    settings: Settings, tmp_path: Path, unused_port: int
) -> None:
    rag = _rag_settings(
        settings,
        tmp_path,
        embedding_base_url=f"http://127.0.0.1:{unused_port}",
        embedding_timeout_s=0.2,
    )
    with make_client(rag) as client:
        promote_to_admin(client)
        created = client.post(
            "/api/lexicon/tags",
            json={"category": "base", "en": "cat", "zh": "猫"},
        )
        assert created.status_code == 201, created.text
        runtime = client.app.state.runtime

        wait_until(lambda: (_index_meta(rag) or {}).get("dirty") is True)
        assert [tag.id for tag in runtime.retrieval.search_tags("a cat")] == ["cat"]
        assert runtime.retrieval.search_tags("kitten") == []

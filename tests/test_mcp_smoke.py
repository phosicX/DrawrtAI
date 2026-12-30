"""MCP 只读服务（#109，ADR-0009 §5）：配置、启动拒绝、限流与官方 SDK 冒烟。"""

from __future__ import annotations

import asyncio
import logging
import socket
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any

import lancedb
import pytest
from mcp import Client
from mcp.client.oauth import BearerAuth
from mcp.shared.exceptions import MCPError
from mcp.types import INVALID_PARAMS
from sqlalchemy.orm import Session
from starlette.testclient import TestClient

from app.core.config import Settings
from app.db.engine import Database, build_engine
from app.db.models import LexiconMeta
from app.db.models import LexiconTag as LexiconTagRow
from app.models.lexicon import CATEGORY_WHITELIST
from app.services.lexicon import LexiconCatalog, LexiconTagItem
from app.services.mcp_server import (
    McpHttpGuard,
    McpStartupError,
    McpTagTools,
    TokenBucket,
    build_mcp_http_app,
    is_loopback_host,
    main,
    validate_listen_settings,
)
from app.services.rag_adapter import LanceTagIndex, OpenAICompatibleEmbeddings
from app.services.rag_factory import build_readonly_retrieval_service
from tests.fake_llm import fake_embedding
from tests.fake_server import FakeHttpServer


def test_mcp_config_defaults() -> None:
    settings = Settings.from_env({})

    assert settings.mcp_host == "127.0.0.1"
    assert settings.mcp_port == 8765
    assert settings.mcp_token is None
    assert settings.mcp_rate_per_min == 60


def test_mcp_config_reads_the_environment() -> None:
    settings = Settings.from_env(
        {
            "DRAWRTAI_MCP_HOST": " 127.0.0.2 ",
            "DRAWRTAI_MCP_PORT": "9001",
            "DRAWRTAI_MCP_TOKEN": "  shared-secret  ",
            "DRAWRTAI_MCP_RATE_PER_MIN": "5",
        }
    )

    assert settings.mcp_host == "127.0.0.2"
    assert settings.mcp_port == 9001
    assert settings.mcp_token == "shared-secret"
    assert settings.mcp_rate_per_min == 5


def test_blank_mcp_token_means_no_token() -> None:
    settings = Settings.from_env({"DRAWRTAI_MCP_TOKEN": "   "})

    assert settings.mcp_token is None


def test_mcp_port_and_rate_must_be_positive_integers() -> None:
    with pytest.raises(ValueError, match="DRAWRTAI_MCP_PORT"):
        Settings.from_env({"DRAWRTAI_MCP_PORT": "0"})
    with pytest.raises(ValueError, match="DRAWRTAI_MCP_RATE_PER_MIN"):
        Settings.from_env({"DRAWRTAI_MCP_RATE_PER_MIN": "fast"})


@pytest.mark.parametrize("host", ["127.0.0.1", "127.0.0.2", "localhost", "LOCALHOST", "::1"])
def test_loopback_hosts_are_recognized(host: str) -> None:
    assert is_loopback_host(host) is True


@pytest.mark.parametrize("host", ["0.0.0.0", "192.168.1.20", "example.com", "::"])
def test_non_loopback_hosts_are_not_loopback(host: str) -> None:
    assert is_loopback_host(host) is False


def test_localhost_must_resolve_to_loopback(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_getaddrinfo(*args: Any, **kwargs: Any) -> list[tuple[Any, ...]]:
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.168.1.20", 0))]

    monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)

    assert is_loopback_host("localhost") is False


def test_non_loopback_listen_requires_a_token() -> None:
    validate_listen_settings(Settings(mcp_host="0.0.0.0", mcp_token="secret"))

    with pytest.raises(McpStartupError, match="DRAWRTAI_MCP_TOKEN"):
        validate_listen_settings(Settings(mcp_host="0.0.0.0", mcp_token=None))


def test_main_refuses_non_loopback_without_token_with_exit_code_2(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert main(settings=Settings(mcp_host="0.0.0.0", mcp_token=None)) == 2

    assert "refusing non-loopback listen without DRAWRTAI_MCP_TOKEN" in capsys.readouterr().err


async def _ok_app(scope, receive, send) -> None:  # type: ignore[no-untyped-def]
    await send(
        {
            "type": "http.response.start",
            "status": 200,
            "headers": [(b"content-type", b"text/plain")],
        }
    )
    await send({"type": "http.response.body", "body": b"ok"})


def test_mcp_guard_requires_the_bearer_token_only_on_the_mcp_path() -> None:
    client = TestClient(McpHttpGuard(_ok_app, token="shared-secret", rate_per_min=60))

    assert client.get("/").status_code == 200
    missing = client.post("/mcp")
    assert missing.status_code == 401
    assert missing.headers["www-authenticate"] == "Bearer"
    assert client.post("/mcp", headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert (
        client.post("/mcp", headers={"Authorization": "Bearer shared-secret"}).status_code
        == 200
    )


def test_mcp_guard_allows_a_loopback_server_without_a_token() -> None:
    client = TestClient(McpHttpGuard(_ok_app, token=None, rate_per_min=60))

    assert client.post("/mcp").status_code == 200


def test_mcp_guard_rate_limits_and_sets_retry_after() -> None:
    client = TestClient(McpHttpGuard(_ok_app, token=None, rate_per_min=2))

    assert client.post("/mcp").status_code == 200
    assert client.post("/mcp").status_code == 200
    limited = client.post("/mcp")
    assert limited.status_code == 429
    assert int(limited.headers["retry-after"]) >= 1
    body = limited.json()
    assert body["jsonrpc"] == "2.0"
    assert body["error"]["code"] == -32000
    assert body["error"]["message"] == "rate_limited"


def test_token_bucket_refills_at_the_configured_rate() -> None:
    now = [0.0]
    bucket = TokenBucket(60, clock=lambda: now[0])

    assert [bucket.acquire() for _ in range(60)] == [None] * 60
    assert bucket.acquire() == pytest.approx(1.0)

    now[0] += 1.0
    assert bucket.acquire() is None


# ---- 官方 SDK / Streamable HTTP 冒烟 ---------------------------------------


class _FakeProvider:
    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        return [fake_embedding(text) for text in texts]


class _McpServer(FakeHttpServer):
    label = "MCP 服务"

    def __init__(self, app: Any) -> None:
        # 有状态 Streamable HTTP 会话靠 Starlette lifespan 启停，不能像假 ComfyUI 那样关掉。
        super().__init__(app, lifespan="on")


def _mcp_settings(settings: Settings, tmp_path: Path, **overrides: Any) -> Settings:
    resolved = replace(
        settings,
        rag_enabled=True,
        embedding_key="test-embedding-key",
        embedding_model="test-embedding",
        lancedb_path=tmp_path / "lancedb",
        mcp_host="127.0.0.1",
        mcp_token="mcp-test-token",
        mcp_rate_per_min=60,
    )
    if overrides:
        resolved = replace(resolved, **overrides)
    return resolved


def _tag(
    tag_id: str,
    *,
    category: str = "base",
    en: str | None = None,
    zh: str = "合成词",
    aliases: Sequence[str] = (),
) -> LexiconTagItem:
    return LexiconTagItem(
        id=tag_id,
        category=category,
        en=en or tag_id,
        zh=zh,
        aliases_zh=list(aliases),
    )


def _insert_tags(
    settings: Settings, tags: Sequence[LexiconTagItem], *, version: int = 1
) -> None:
    engine = build_engine(settings)
    try:
        with Session(engine) as session:
            meta = session.get(LexiconMeta, 1)
            if meta is None:
                session.add(LexiconMeta(id=1, version=version))
            else:
                meta.version = version
            for tag in tags:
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
    finally:
        engine.dispose()


def _set_version(settings: Settings, version: int) -> None:
    engine = build_engine(settings)
    try:
        with Session(engine) as session:
            meta = session.get(LexiconMeta, 1)
            assert meta is not None
            meta.version = version
            session.commit()
    finally:
        engine.dispose()


def _db_version(settings: Settings) -> int:
    engine = build_engine(settings)
    try:
        with Session(engine) as session:
            meta = session.get(LexiconMeta, 1)
            return int(meta.version) if meta is not None else 0
    finally:
        engine.dispose()


def _build_index(
    settings: Settings, tags: Sequence[LexiconTagItem], *, version: int = 1
) -> None:
    index = LanceTagIndex(
        settings.effective_lancedb_path(), OpenAICompatibleEmbeddings(_FakeProvider())
    )
    try:
        index.rebuild(tags, model=settings.embedding_model, version=version)
    finally:
        index.close()


def _index_meta(settings: Settings) -> dict[str, Any] | None:
    database = lancedb.connect(str(settings.effective_lancedb_path()))
    try:
        if "index_meta" not in database.list_tables():
            return None
        rows = database.open_table("index_meta").to_arrow().to_pylist()
        return dict(rows[0]) if rows else None
    finally:
        database.close()


@contextmanager
def _running_mcp(settings: Settings) -> Iterator[_McpServer]:
    db = Database(settings)
    db.start()
    lexicon = LexiconCatalog(db)
    retrieval = build_readonly_retrieval_service(lexicon, settings)
    try:
        app = build_mcp_http_app(McpTagTools(lexicon, retrieval), settings)
        with _McpServer(app) as server:
            yield server
    finally:
        retrieval.stop()
        db.stop()


def _mcp_url(server: _McpServer) -> str:
    return f"{server.base_url}/mcp"


async def _smoke_client(server: _McpServer, token: str) -> None:
    async with Client(_mcp_url(server), auth=BearerAuth(token), mode="legacy") as client:
        assert client.protocol_version == "2025-11-25"
        listed = await client.list_tools()
        tools = {tool.name: tool for tool in listed.tools}
        assert set(tools) == {"list_categories", "search_tags", "random_tags"}
        assert "suggest_prompt" not in tools

        search_schema = tools["search_tags"].input_schema
        assert set(search_schema["properties"]) == {"query", "category", "limit"}
        assert search_schema["required"] == ["query"]
        assert search_schema["properties"]["limit"]["default"] == 6

        random_schema = tools["random_tags"].input_schema
        assert set(random_schema["properties"]) == {"category", "count", "polarity"}
        assert random_schema["properties"]["count"]["default"] == 3
        assert random_schema["properties"]["polarity"]["default"] == "positive"

        categories = await client.call_tool("list_categories", {})
        assert categories.is_error is False
        assert categories.structured_content == {"result": list(CATEGORY_WHITELIST)}

        found = await client.call_tool("search_tags", {"query": "a cat girl", "limit": 3})
        assert found.is_error is False
        hits = found.structured_content["result"]
        assert hits[0]["id"] == "cat"
        assert hits[0]["en"] == "cat"
        assert hits[0]["zh"] == "猫"
        for tag in hits:
            assert set(tag) == {"id", "category", "en", "zh", "aliases_zh"}

        semantic = await client.call_tool("search_tags", {"query": "kitten", "limit": 1})
        assert [tag["id"] for tag in semantic.structured_content["result"]] == ["cat"]

        filtered = await client.call_tool(
            "search_tags", {"query": "blue", "category": "style"}
        )
        assert [tag["id"] for tag in filtered.structured_content["result"]] == ["blue_sky"]

        positive = await client.call_tool("random_tags", {"count": 2})
        picked = positive.structured_content["result"]
        assert len(picked) == 2
        assert len({tag["id"] for tag in picked}) == 2
        assert all(tag["category"] != "negative" for tag in picked)
        for tag in picked:
            assert set(tag) == {"id", "category", "en", "zh", "aliases_zh"}

        negative = await client.call_tool(
            "random_tags",
            {"category": "negative", "count": 5, "polarity": "negative"},
        )
        assert [tag["id"] for tag in negative.structured_content["result"]] == ["blurry"]

        wrong_pool = await client.call_tool("random_tags", {"category": "negative"})
        assert wrong_pool.structured_content["result"] == []

        with pytest.raises(MCPError) as empty_query:
            await client.call_tool("search_tags", {"query": "   "})
        assert empty_query.value.code == INVALID_PARAMS

        with pytest.raises(MCPError) as zero_limit:
            await client.call_tool("search_tags", {"query": "cat", "limit": 0})
        assert zero_limit.value.code == INVALID_PARAMS

        with pytest.raises(MCPError) as bad_category:
            await client.call_tool(
                "search_tags", {"query": "cat", "category": "not-a-category"}
            )
        assert bad_category.value.code == INVALID_PARAMS

        with pytest.raises(MCPError) as bad_polarity:
            await client.call_tool("random_tags", {"polarity": "sideways"})
        assert bad_polarity.value.code == INVALID_PARAMS

        with pytest.raises(MCPError) as too_many:
            await client.call_tool("random_tags", {"count": 999})
        assert too_many.value.code == INVALID_PARAMS


def test_mcp_smoke_over_streamable_http(settings: Settings, tmp_path: Path) -> None:
    resolved = _mcp_settings(settings, tmp_path)
    tags = [
        _tag("cat", en="cat", zh="猫"),
        _tag("dog", en="dog", zh="狗"),
        # 给 unrelated 词条一个非零方向：fake_embedding 对认不出的文本会给近零向量，
        # 在 squared-L2 下反而离所有 query 都近，会让"语义检索"断言失去意义。
        _tag("blue_sky", category="style", en="blue sky style", zh="蓝天画风"),
        _tag("blurry", category="negative", en="blurry", zh="画风模糊"),
    ]
    _insert_tags(resolved, tags, version=1)
    _build_index(resolved, tags, version=1)

    with _running_mcp(resolved) as server:
        before_meta = _index_meta(resolved)
        before_version = _db_version(resolved)

        asyncio.run(_smoke_client(server, resolved.mcp_token or ""))

        assert _index_meta(resolved) == before_meta
        assert _db_version(resolved) == before_version


async def _call_tool(
    server: _McpServer, token: str, name: str, arguments: dict[str, Any]
) -> Any:
    async with Client(_mcp_url(server), auth=BearerAuth(token), mode="legacy") as client:
        result = await client.call_tool(name, arguments)
        assert result.is_error is False
        return result.structured_content["result"]


def test_mcp_search_degrades_to_keywords_when_the_index_is_stale(
    settings: Settings, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    resolved = _mcp_settings(settings, tmp_path)
    tags = [_tag("cat", en="cat", zh="猫"), _tag("dog", en="dog", zh="狗")]
    _insert_tags(resolved, tags, version=1)
    _build_index(resolved, tags, version=1)
    _set_version(resolved, 2)

    with _running_mcp(resolved) as server, caplog.at_level(
        logging.WARNING, logger="drawrtai"
    ):
        result = asyncio.run(
            _call_tool(server, resolved.mcp_token or "", "search_tags", {"query": "a cat"})
        )

    assert [tag["id"] for tag in result] == ["cat"]
    assert any(
        record.levelno == logging.WARNING
        and "rag retrieval" in record.getMessage()
        and "degraded=True" in record.getMessage()
        and "version_mismatch" in record.getMessage()
        for record in caplog.records
        if record.name == "drawrtai"
    )


def test_mcp_retrieval_never_creates_an_index(
    settings: Settings, tmp_path: Path
) -> None:
    resolved = _mcp_settings(
        settings, tmp_path, lancedb_path=tmp_path / "missing-lancedb"
    )
    _insert_tags(resolved, [_tag("cat", en="cat", zh="猫")], version=1)
    db = Database(resolved)
    db.start()
    try:
        retrieval = build_readonly_retrieval_service(LexiconCatalog(db), resolved)
        try:
            assert [tag.id for tag in retrieval.search_tags("a cat")] == ["cat"]
            assert not resolved.effective_lancedb_path().exists()
        finally:
            retrieval.stop()
    finally:
        db.stop()


def test_mcp_search_is_disabled_when_rag_is_disabled(
    settings: Settings, tmp_path: Path
) -> None:
    resolved = _mcp_settings(settings, tmp_path, rag_enabled=False)
    _insert_tags(resolved, [_tag("cat", en="cat", zh="猫")], version=1)
    db = Database(resolved)
    db.start()
    try:
        lexicon = LexiconCatalog(db)
        retrieval = build_readonly_retrieval_service(lexicon, resolved)
        try:
            tools = McpTagTools(lexicon, retrieval)
            assert tools.search_tags("a cat") == []
            assert [tag["id"] for tag in tools.random_tags(count=1)] == ["cat"]
        finally:
            retrieval.stop()
    finally:
        db.stop()


def test_mcp_rate_limit_surfaces_to_the_official_client(
    settings: Settings, tmp_path: Path
) -> None:
    resolved = _mcp_settings(settings, tmp_path, mcp_rate_per_min=2)
    _insert_tags(resolved, [_tag("cat", en="cat", zh="猫")], version=1)

    async def limited() -> None:
        with _running_mcp(resolved) as server:
            async with Client(
                _mcp_url(server), auth=BearerAuth("mcp-test-token"), mode="legacy"
            ) as client:
                with pytest.raises(MCPError):
                    await client.list_tools()

    asyncio.run(limited())

"""MCP 只读服务（#109，ADR-0009 §5 决定 25–27）。

独立进程、Streamable HTTP；这里放进程级的配置校验、Bearer 鉴权、令牌桶限流与 ASGI 装配。
工具逻辑不在这里直接读库：只读词库目录与检索服务通过 `McpTagTools` 注入。
"""

from __future__ import annotations

import hmac
import ipaddress
import logging
import math
import random
import socket
import sys
import threading
import time
from collections.abc import Callable, Sequence
from typing import Any, TypeVar

import uvicorn
from mcp.server import MCPServer
from mcp.shared.exceptions import MCPError
from mcp.types import INVALID_PARAMS
from starlette.types import ASGIApp, Receive, Scope, Send

from app.core.config import Settings
from app.core.logging import setup_logging
from app.db.engine import Database, DatabaseStartupError
from app.models.lexicon import CATEGORY_WHITELIST, NEGATIVE_CATEGORY
from app.services.lexicon import LexiconCatalog, LexiconReader, LexiconTagItem
from app.services.rag_factory import build_readonly_retrieval_service
from app.services.rag_service import DEFAULT_TOP_K
from app.services.rag_types import TagRetriever

logger = logging.getLogger("drawrtai")

MCP_PATH = "/mcp"
MAX_QUERY_CHARS = 500
MAX_SEARCH_LIMIT = 50
MAX_RANDOM_COUNT = 20
DEFAULT_RANDOM_COUNT = 3
POLARITY_POSITIVE = "positive"
POLARITY_NEGATIVE = "negative"
_POLARITIES = frozenset({POLARITY_POSITIVE, POLARITY_NEGATIVE})

_T = TypeVar("_T")

_RATE_LIMITED_BODY = (
    b'{"jsonrpc":"2.0","id":null,"error":{"code":-32000,"message":"rate_limited"}}'
)


class McpStartupError(RuntimeError):
    """监听配置不允许启动：非回环且没有 `DRAWRTAI_MCP_TOKEN`。"""


def is_loopback_host(host: str) -> bool:
    """只把字面回环地址与解析后全部为回环地址的 `localhost` 当回环。"""

    normalized = host.strip().strip("[]").lower()
    if normalized == "localhost":
        try:
            infos = socket.getaddrinfo(normalized, None, type=socket.SOCK_STREAM)
        except OSError:
            return False
        addresses = {
            str(info[4][0]) for info in infos if len(info) > 4 and info[4]
        }
        return bool(addresses) and all(_is_loopback_address(a) for a in addresses)
    return _is_loopback_address(normalized)


def _is_loopback_address(value: str) -> bool:
    try:
        return ipaddress.ip_address(value.strip("[]")).is_loopback
    except ValueError:
        return False


def validate_listen_settings(settings: Settings) -> None:
    """非回环监听必须设置 token，否则拒绝启动（ADR-0009 决定 26）。"""

    if is_loopback_host(settings.mcp_host) or settings.mcp_token:
        return
    raise McpStartupError("refusing non-loopback listen without DRAWRTAI_MCP_TOKEN")


class TokenBucket:
    """进程内令牌桶：容量 = 每分钟次数，按秒匀速补充；超限返回需等待的秒数。"""

    def __init__(
        self,
        rate_per_min: int,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if rate_per_min <= 0:
            raise ValueError("rate_per_min 必须是正整数")
        self._capacity = float(rate_per_min)
        self._rate_per_second = rate_per_min / 60.0
        self._tokens = float(rate_per_min)
        self._clock = clock
        self._updated = clock()
        self._lock = threading.Lock()

    def acquire(self) -> float | None:
        """取一个令牌：成功返回 None，否则返回到下一个令牌可用的等待秒数。"""

        with self._lock:
            now = self._clock()
            elapsed = max(0.0, now - self._updated)
            self._tokens = min(
                self._capacity, self._tokens + elapsed * self._rate_per_second
            )
            self._updated = now
            if self._tokens >= 1.0:
                self._tokens -= 1.0
                return None
            return (1.0 - self._tokens) / self._rate_per_second


class McpHttpGuard:
    """只拦 `/mcp` 的纯 ASGI 包装：Bearer 401、令牌桶 429，其它路径原样放行。"""

    def __init__(
        self,
        app: ASGIApp,
        *,
        token: str | None,
        rate_per_min: int,
        path: str = MCP_PATH,
    ) -> None:
        self._app = app
        self._token = token.encode("utf-8") if token else None
        self._path = path.rstrip("/") or "/"
        self._bucket = TokenBucket(rate_per_min)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not self._is_guarded(scope.get("path", "")):
            await self._app(scope, receive, send)
            return
        if self._token is not None and not self._authorized(scope.get("headers", [])):
            await _send_json(
                send,
                401,
                b'{"error":"unauthorized"}',
                extra_headers=[(b"www-authenticate", b"Bearer")],
            )
            return
        retry_after = self._bucket.acquire()
        if retry_after is not None:
            seconds = str(max(1, math.ceil(retry_after))).encode("ascii")
            await _send_json(
                send,
                429,
                _RATE_LIMITED_BODY,
                extra_headers=[(b"retry-after", seconds)],
            )
            return
        await self._app(scope, receive, send)

    def _is_guarded(self, path: str) -> bool:
        return path == self._path or path.startswith(self._path + "/")

    def _authorized(self, headers: Sequence[tuple[bytes, bytes]]) -> bool:
        expected = self._token
        if expected is None:
            return True
        for name, value in headers:
            if name.lower() != b"authorization":
                continue
            scheme, _, credential = value.partition(b" ")
            if scheme.lower() != b"bearer":
                return False
            return hmac.compare_digest(credential.strip(), expected)
        return False


async def _send_json(
    send: Send,
    status: int,
    body: bytes,
    *,
    extra_headers: Sequence[tuple[bytes, bytes]] = (),
) -> None:
    headers = [
        (b"content-type", b"application/json; charset=utf-8"),
        (b"content-length", str(len(body)).encode("ascii")),
        *extra_headers,
    ]
    await send({"type": "http.response.start", "status": status, "headers": headers})
    await send({"type": "http.response.body", "body": body})


class McpInvalidArgument(ValueError):
    """工具参数不合法：转成 MCP 协议错误 -32602，不新增应用错误码。"""


def _clean_query(query: str) -> str:
    clean = query.strip()
    if not clean:
        raise McpInvalidArgument("query 不能为空")
    if len(clean) > MAX_QUERY_CHARS:
        raise McpInvalidArgument(f"query 不能超过 {MAX_QUERY_CHARS} 个字符")
    return clean


def _validate_category(category: str | None) -> None:
    if category is not None and category not in CATEGORY_WHITELIST:
        raise McpInvalidArgument("category 不在词库分类白名单内")


def _validate_limit(limit: int) -> None:
    if limit < 1 or limit > MAX_SEARCH_LIMIT:
        raise McpInvalidArgument(f"limit 必须在 1–{MAX_SEARCH_LIMIT} 之间")


def _validate_count(count: int) -> None:
    if count < 1 or count > MAX_RANDOM_COUNT:
        raise McpInvalidArgument(f"count 必须在 1–{MAX_RANDOM_COUNT} 之间")


def _validate_polarity(polarity: str) -> None:
    if polarity not in _POLARITIES:
        raise McpInvalidArgument("polarity 只能是 positive 或 negative")


def _in_default_pool(category: str, polarity: str) -> bool:
    if polarity == POLARITY_NEGATIVE:
        return category == NEGATIVE_CATEGORY
    return category != NEGATIVE_CATEGORY


def _tag_payload(tag: LexiconTagItem) -> dict[str, Any]:
    """只返回公开的五个字段；审计字段、用户数据、密钥永远不在这里出现。"""

    return {
        "id": tag.id,
        "category": tag.category,
        "en": tag.en,
        "zh": tag.zh,
        "aliases_zh": list(tag.aliases_zh),
    }


class McpTagTools:
    """三个只读工具的逻辑：列分类、混合检索、按默认正/负池随机取词条。"""

    def __init__(
        self,
        lexicon: LexiconReader,
        retrieval: TagRetriever,
    ) -> None:
        self._lexicon = lexicon
        self._retrieval = retrieval

    def list_categories(self) -> list[str]:
        return list(CATEGORY_WHITELIST)

    def search_tags(
        self,
        query: str,
        *,
        category: str | None = None,
        limit: int = DEFAULT_TOP_K,
    ) -> list[dict[str, Any]]:
        clean_query = _clean_query(query)
        _validate_category(category)
        _validate_limit(limit)
        try:
            tags = self._retrieval.search_tags(
                clean_query, category=category, limit=limit
            )
        except Exception as exc:
            logger.warning("mcp retrieval failed reason=%s", type(exc).__name__)
            return []
        return [_tag_payload(tag) for tag in tags]

    def random_tags(
        self,
        *,
        category: str | None = None,
        count: int = DEFAULT_RANDOM_COUNT,
        polarity: str = POLARITY_POSITIVE,
    ) -> list[dict[str, Any]]:
        _validate_category(category)
        _validate_count(count)
        _validate_polarity(polarity)
        try:
            listed = self._lexicon.list_tags()
        except Exception as exc:
            logger.warning("mcp random_tags degraded reason=%s", type(exc).__name__)
            return []
        pool = [
            tag
            for tag in listed.tags
            if _in_default_pool(tag.category, polarity)
            and (category is None or tag.category == category)
        ]
        if not pool:
            return []
        picked = random.sample(pool, k=min(count, len(pool)))
        return [_tag_payload(tag) for tag in picked]


def _tool_call(call: Callable[[], _T]) -> _T:
    try:
        return call()
    except McpInvalidArgument as exc:
        raise MCPError(INVALID_PARAMS, str(exc)) from exc


def build_mcp_server(tools: McpTagTools) -> MCPServer:
    """注册三个只读工具；不做 `suggest_prompt`（会调 LLM，另开票）。"""

    server = MCPServer(
        name="drawrtai-lexicon",
        instructions=(
            "DrawrtAI 词库只读工具：列分类、检索词条、随机抽词条；"
            "不读取用户数据、图片或密钥。"
        ),
    )

    @server.tool()
    def list_categories() -> list[str]:
        """列出词库的 19 个分类（白名单顺序）。"""

        return tools.list_categories()

    @server.tool()
    def search_tags(
        query: str,
        category: str | None = None,
        limit: int = DEFAULT_TOP_K,
    ) -> list[dict[str, Any]]:
        """按自然语言检索词条（混合检索，失败退关键词）；limit 默认 6（1–50）。"""

        return _tool_call(
            lambda: tools.search_tags(query, category=category, limit=limit)
        )

    @server.tool()
    def random_tags(
        category: str | None = None,
        count: int = DEFAULT_RANDOM_COUNT,
        polarity: str = POLARITY_POSITIVE,
    ) -> list[dict[str, Any]]:
        """随机抽取词条：polarity 选默认正向/负向池，count 默认 3（1–20）。"""

        return _tool_call(
            lambda: tools.random_tags(
                category=category, count=count, polarity=polarity
            )
        )

    return server


def build_mcp_http_app(tools: McpTagTools, settings: Settings) -> ASGIApp:
    """官方 Starlette app + 鉴权/限流包装；路径固定 `/mcp`，单 worker 才能守住限额。"""

    server = build_mcp_server(tools)
    app = server.streamable_http_app(
        streamable_http_path=MCP_PATH, host=settings.mcp_host
    )
    return McpHttpGuard(
        app, token=settings.mcp_token, rate_per_min=settings.mcp_rate_per_min
    )


def main(*, settings: Settings | None = None) -> int:
    """脚本入口：先做监听安全校验，再起独立的 MCP 进程。"""

    try:
        resolved = settings or Settings.from_env()
    except ValueError as exc:
        print(f"mcp_server: {exc}", file=sys.stderr)
        return 1
    try:
        validate_listen_settings(resolved)
    except McpStartupError as exc:
        print(f"mcp_server: {exc}", file=sys.stderr)
        return 2
    return _serve(resolved)


def _serve(settings: Settings) -> int:
    setup_logging()
    db = Database(settings)
    try:
        try:
            db.start()
        except DatabaseStartupError as exc:
            print(f"mcp_server: {exc}", file=sys.stderr)
            return 1
        lexicon = LexiconCatalog(db)
        retrieval = build_readonly_retrieval_service(lexicon, settings)
        try:
            app = build_mcp_http_app(McpTagTools(lexicon, retrieval), settings)
            logger.info(
                "mcp server listen=%s:%s path=%s auth=%s rate_per_min=%d",
                settings.mcp_host,
                settings.mcp_port,
                MCP_PATH,
                "bearer" if settings.mcp_token else "none",
                settings.mcp_rate_per_min,
            )
            # 单 worker：令牌桶是进程内的，多 worker 会把限流成倍放大。
            uvicorn.run(
                app,
                host=settings.mcp_host,
                port=settings.mcp_port,
                log_level="info",
            )
        finally:
            retrieval.stop()
        return 0
    finally:
        db.stop()

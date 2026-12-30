r"""MCP 客户端冒烟（#109）：用官方 SDK client 对 Streamable HTTP 端点走通三个只读工具。

用法（在仓库根）：

    .\.venv\Scripts\python.exe scripts\mcp_smoke.py

脚本会在回环地址的随机端口上起一份只读 MCP 服务（沿用 `.env` 的词库 / 索引 / token 配置），
用 `mcp==2.4.1` 的 `Client` 走 initialize → tools/list → tools/call，跑完即停；
不需要先手动启动 `scripts/mcp_server.py`，也不依赖 ComfyUI 或外部 LLM。
"""

from __future__ import annotations

import asyncio
import json
import socket
import sys
import threading
import time
from dataclasses import replace
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import uvicorn  # noqa: E402
from mcp import Client  # noqa: E402
from mcp.client.oauth import BearerAuth  # noqa: E402

from app.core.config import Settings  # noqa: E402
from app.db.engine import Database, DatabaseStartupError  # noqa: E402
from app.services.lexicon import LexiconCatalog  # noqa: E402
from app.services.mcp_server import McpTagTools, build_mcp_http_app  # noqa: E402
from app.services.rag_factory import build_readonly_retrieval_service  # noqa: E402


def _bind_loopback_socket() -> socket.socket:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", 0))
    return sock


async def _run_client(url: str, token: str | None) -> None:
    auth = BearerAuth(token) if token else None
    async with Client(url, auth=auth, mode="legacy") as client:
        print(f"protocol={client.protocol_version}")
        listed = await client.list_tools()
        print("tools=" + ",".join(tool.name for tool in listed.tools))
        calls: tuple[tuple[str, dict[str, object]], ...] = (
            ("list_categories", {}),
            ("search_tags", {"query": "a cat girl", "limit": 3}),
            ("random_tags", {"count": 2}),
        )
        for name, arguments in calls:
            result = await client.call_tool(name, arguments)
            payload = result.structured_content
            print(f"{name} is_error={result.is_error} -> {json.dumps(payload, ensure_ascii=False)}")
            if result.is_error:
                raise RuntimeError(f"{name} returned an error result")


def main() -> int:
    try:
        base = Settings.from_env()
    except ValueError as exc:
        print(f"mcp_smoke: {exc}", file=sys.stderr)
        return 1

    sock = _bind_loopback_socket()
    port = int(sock.getsockname()[1])
    # 冒烟只起在回环随机端口；放宽限流阈值，避免客户端握手几次请求就把自己限掉。
    settings = replace(
        base,
        mcp_host="127.0.0.1",
        mcp_port=port,
        mcp_rate_per_min=max(base.mcp_rate_per_min, 30),
    )

    db = Database(settings)
    try:
        db.start()
    except DatabaseStartupError as exc:
        sock.close()
        print(f"mcp_smoke: {exc}", file=sys.stderr)
        return 1

    lexicon = LexiconCatalog(db)
    retrieval = build_readonly_retrieval_service(lexicon, settings)
    server: uvicorn.Server | None = None
    thread: threading.Thread | None = None
    try:
        app = build_mcp_http_app(McpTagTools(lexicon, retrieval), settings)
        config = uvicorn.Config(
            app, log_level="warning", access_log=False, lifespan="on"
        )
        server = uvicorn.Server(config)
        thread = threading.Thread(
            target=server.run, kwargs={"sockets": [sock]}, daemon=True
        )
        thread.start()

        deadline = time.monotonic() + 10
        while not server.started:
            if time.monotonic() > deadline or not thread.is_alive():
                print("mcp_smoke: 服务没能在 10s 内启动", file=sys.stderr)
                return 1
            time.sleep(0.02)

        url = f"http://127.0.0.1:{port}/mcp"
        try:
            asyncio.run(_run_client(url, settings.mcp_token))
        except Exception as exc:  # noqa: BLE001 - 冒烟脚本把失败原因打印出来并返回 1
            print(f"mcp_smoke: 客户端调用失败（{type(exc).__name__}）", file=sys.stderr)
            return 1
        print("mcp smoke: ok")
        return 0
    finally:
        if server is not None:
            server.should_exit = True
        if thread is not None:
            thread.join(timeout=10)
        retrieval.stop()
        db.stop()


if __name__ == "__main__":
    raise SystemExit(main())

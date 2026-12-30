# MCP 只读服务（v0.4，#109）

DrawrtAI 通过一个**独立进程**把词库以 MCP（Model Context Protocol）的 Streamable HTTP
端点暴露给外部 client。它不挂进 FastAPI，不加路由、不加 lifespan，主应用的生成、审核与
前端不依赖它；进程挂了或连不上，只影响 MCP 工具本身。

设计依据：[`ADR-0009`](adr/0009-lexicon-rag-mcp.md) §5 决定 25–27；术语见 [`GLOSSARY.md`](../GLOSSARY.md)
的「MCP 工具 / MCP 冒烟」。

## 1. 启动

在仓库根执行（先按 [`README.md`](../README.md) 配好 `.env` 的 `DATABASE_URL`，并已有词库表）：

```powershell
.\.venv\Scripts\python.exe scripts\mcp_server.py
```

- 默认监听 `127.0.0.1:8765`，路径固定 **`/mcp`**，完整地址是 `http://127.0.0.1:8765/mcp`。
  `/` 是 404；`/mcp/` 是 307 重定向，client 配置请写准 `/mcp`。
- 单 uvicorn worker（令牌桶是进程内的；多 worker 会把限额成倍放大）。
- 不依赖 ComfyUI，也不调用云端 LLM；embedding key 没配或索引缺失/过期时，检索自动退
  **纯关键词**（见 §5）。
- 进程启动只校验词库所在的数据库；数据库不可用/缺表时打印原因并以退出码 1 退出。

演示用客户端冒烟（自行在回环随机端口起一份只读服务，沿用当前 `.env` 的词库配置与 token）：

```powershell
.\.venv\Scripts\python.exe scripts\mcp_smoke.py
```

## 2. 环境变量

| 变量 | 默认 | 说明 |
|---|---|---|
| `DRAWRTAI_MCP_HOST` | `127.0.0.1` | 监听地址；只有字面回环地址与 `localhost` 算回环 |
| `DRAWRTAI_MCP_PORT` | `8765` | 监听端口（正整数） |
| `DRAWRTAI_MCP_TOKEN` | 空 | 回环监听时可空；**非回环监听必须设置**，否则拒绝启动（退出码 2，文案 `refusing non-loopback listen without DRAWRTAI_MCP_TOKEN`） |
| `DRAWRTAI_MCP_RATE_PER_MIN` | `60` | 进程内令牌桶容量，按分钟补充；按进入 `/mcp` 的 HTTP 请求计数（含握手与 SSE 连接请求） |

词库与检索直接复用主应用已有配置：`DATABASE_URL`、`DRAWRTAI_EMBEDDING_KEY`（回退
`DRAWRTAI_PROMPT_KEY`）、`DRAWRTAI_EMBEDDING_BASE_URL`（回退 `DRAWRTAI_LLM_BASE_URL`）、
`DRAWRTAI_EMBEDDING_MODEL`、`DRAWRTAI_EMBEDDING_TIMEOUT_S`、`DRAWRTAI_LANCEDB_PATH`。

> MCP 进程同样受 `DRAWRTAI_RAG_ENABLED` 控制：false 时 `search_tags` 不检索（返回 `[]`），
> `list_categories` / `random_tags` 仍可用。MCP 进程始终只读词库/索引；索引过期或不可用时退关键词，
> 不自行重建。

非回环示例（只建议在可信局域网使用，并设长随机 token）：

```powershell
$env:DRAWRTAI_MCP_HOST = '0.0.0.0'
$env:DRAWRTAI_MCP_TOKEN = '<随机长 token>'
.\.venv\Scripts\python.exe scripts\mcp_server.py
```

## 3. 鉴权与限流

- 设置 `DRAWRTAI_MCP_TOKEN` 后，`/mcp` 只接受 `Authorization: Bearer <token>`；缺失或错误返回
  **401** + `WWW-Authenticate: Bearer`。token 用常量时间比较，不写日志。
- 令牌桶容量 = `DRAWRTAI_MCP_RATE_PER_MIN`，每秒补充 `rate / 60` 个；超限返回 **429** +
  `Retry-After`（秒）+ JSON-RPC 错误体（`code=-32000`, `message="rate_limited"`）。这是 MCP
  传输层的协议错误，不是应用稳定错误码；官方 2.x client 会把它变成 `MCPError`（不是网络超时）。
- 只有 `/mcp`（及其子路径）被鉴权/限流，其它路径仍由 Starlette 回 404。
- 不新增稳定错误码（应用仍是 15 个）。

## 4. 工具

只暴露三个只读工具；**不做 `suggest_prompt`**（会调 LLM，另开票）。工具只读词库与向量索引，
不读取用户数据、图片、密钥，也不暴露数据库。

统一输出（`mcp==2.4.1` 的 list 返回）：工具返回 JSON 数组时，client 看到
`structured_content == {"result": [...]}`，`content` 里是对应的 JSON 文本；正常 `is_error` 为
`false`。词条对象只有下面五个字段：

```json
{
  "id": "silver_hair",
  "category": "hair",
  "en": "silver hair",
  "zh": "银发",
  "aliases_zh": ["银丝"]
}
```

不包含创建者/修改者、时间戳、软删标记或任何用户信息。

### `list_categories()`

无参数。返回词库 19 个分类 id，按白名单顺序：

```
style, artist, composition, camera, lighting, base, body, pose, expression,
hair, face, clothing, accessory, environment, weather, props, negative, extra, text
```

### `search_tags(query, category?, limit?)`

| 参数 | 类型 | 默认 | 约束 |
|---|---|---|---|
| `query` | string（必填） | — | 去首尾空白后 1–500 字符 |
| `category` | string \| null | null | 必须是上面 19 个分类之一；不传 = 全分类 |
| `limit` | integer | `6` | 1–50 |

行为：进程内混合检索（向量召回 + 英文/中文/别名关键词匹配，合并去重后取 top-k）；
`category` 同时过滤两条召回路径。索引缺失、模型/维度不匹配、词库版本过期或 embedding
不可用时退纯关键词；日志只记条数、词条 id、top_k、耗时、降级原因，**不记 query 原文、不记
词条全文**。返回词条数组。

### `random_tags(category?, count?, polarity?)`

| 参数 | 类型 | 默认 | 约束 |
|---|---|---|---|
| `category` | string \| null | null | 19 个分类之一；不传 = 不按分类过滤 |
| `count` | integer | `3` | 1–20；池不足时返回全部，不重复 |
| `polarity` | string | `"positive"` | `positive` 或 `negative` |

默认正/负池（数据层不存极性，ADR-0009 决定 15）：`positive` = 除 `negative` 以外的 18 类；
`negative` = 仅 `negative` 分类。`category` 在默认池上再过滤——例如
`random_tags(category="negative", polarity="negative")` 取负向词；若 `category="negative"` 却仍用
默认 `positive`，池为空（返回 `[]`）。返回词条数组。

### 参数错误

参数不在约束内（空 query、未知分类、`limit`/`count` 越界、非法 `polarity`）返回 JSON-RPC
**`-32602`（Invalid params）**，官方 client 抛 `MCPError`；不产生应用错误码。schema 类型错误
（例如 `limit` 传字符串）由 SDK 校验并以 `is_error` 工具结果返回。

## 5. 只读与降级

- 三个工具只会调用 `LexiconCatalog.list_tags()` 与 `RagRetrievalService.search_tags()`；
  **不调用**启动重建、增量 upsert/delete、`mark_dirty` 或任何写索引 API。
- MCP 进程**不会创建** `DRAWRTAI_LANCEDB_PATH` 目录；索引不存在时直接退关键词。
- 每次检索前由检索层校验 `index_meta`（模型、维度、`dirty`、词库版本）；MCP 进程与主应用共用
  同一份降级日志：校验不通过时记一条 `rag retrieval ... degraded=True ... reason=version_mismatch`
  的 warning，并继续用关键词结果。
- 索引由主应用或 `scripts/lexicon/build_index.py` 生成/维护；管理员增删改后的增量同步也在主应用。

## 6. Client 配置示例

通用远程 MCP client 的 JSON 配置（不同客户端的键名可能略有差异，`type` 也可能是 `transport`）：

```json
{
  "mcpServers": {
    "drawrtai": {
      "type": "http",
      "url": "http://127.0.0.1:8765/mcp",
      "headers": {
        "Authorization": "Bearer <DRAWRTAI_MCP_TOKEN>"
      }
    }
  }
}
```

回环且未设 token 时去掉 `headers`。

官方 Python SDK `mcp==2.4.1` 示例（v2 与 v1 的 API 不同：`MCPServer` / `Client` / `httpx2`）：

```python
import asyncio

from mcp import Client
from mcp.client.oauth import BearerAuth


async def main() -> None:
    async with Client(
        "http://127.0.0.1:8765/mcp",
        mode="legacy",  # 走 initialize → tools/list → tools/call；默认 auto 走 server/discover
        auth=BearerAuth("<DRAWRTAI_MCP_TOKEN>"),  # 回环且未设 token 时省略 auth
    ) as client:
        tools = await client.list_tools()
        print([tool.name for tool in tools.tools])
        result = await client.call_tool("search_tags", {"query": "a cat girl"})
        print(result.structured_content)


asyncio.run(main())
```

- client 用 `mode="legacy"` 时协议版本是 `2025-11-25`，握手是 `initialize → initialized`；
  默认 `mode="auto"` 会先走 `server/discover`（2026-07-28），**没有** `initialize`。两种服务端都支持。
- 使用自定义 `httpx2.AsyncClient` 时可自行加 header；不要用旧 `httpx.AsyncClient` 配 `auth=`。
- 回环 HTTP 允许 `BearerAuth`；非回环 HTTP 需要 `BearerAuth(token, allow_insecure_http=True)`
  （或按 client 文档配置 TLS）。生产上仍按 ADR-0003 不暴露公网。

## 7. 冒烟与测试

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_mcp_smoke.py
.\.venv\Scripts\python.exe scripts\mcp_smoke.py
```

`tests/test_mcp_smoke.py` 全程非 GPU、无外网：临时 SQLite + fake embedding + 临时 LanceDB
目录 + 本地 uvicorn 起真实的 Streamable HTTP 服务，用官方 SDK client 走
`initialize → tools/list → tools/call`，并断言：

- 工具集合恰为三个（无 `suggest_prompt`），schema/默认值正确；
- 默认只监听回环、非回环无 token 以退出码 2 拒启；Bearer 401、429 限流（含 `Retry-After`）；
- 工具返回的字段只有公开五字段；调用前后词库版本与索引元数据不变、索引不存在时不会被创建；
- 词库版本过期时退关键词并记 warning（`version_mismatch`）。

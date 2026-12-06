# DrawrtAI v0.1 API 契约

本文件是前后端并行的**唯一契约**。代码里的可执行副本是 `app/models/api.py`（请求/响应模型）
与 `app/core/errors.py`（错误码）；服务起来后 `GET /docs` 是同一份东西的 OpenAPI 渲染。

> 改契约的顺序：先改本文件 → 再改 `app/models/api.py` 与 `app/core/errors.py` → 最后改实现与测试。
> `tests/test_errors.py` 会守住「本文件的错误码表 == 代码里的枚举」。

- 版本：v0.1.0
- 基址：同源，路径前缀 `/api`
- 编码：请求与响应都是 `application/json`（图片端点除外）
- 无账号、无会话：拿到任务号就能查（ADR-0003）

## 1. 通用错误体

所有业务错误共用一种形状，`code` 是稳定的八个错误码之一：

```json
{
  "error": {
    "code": "E_BAD_REQUEST",
    "message": "请求参数不合法",
    "detail": [
      {"loc": "body.prompt", "msg": "String should have at least 1 character", "type": "string_too_short"}
    ]
  }
}
```

`detail` 可选，只用于排查，前端不应依赖它的结构：单值错误时可能是对象，多个校验错误时是数组。

### 错误码表

| code | HTTP | 含义 / 触发场景 |
|---|---|---|
| `E_BAD_REQUEST` | 400 | 入参校验失败、任务号或图片序号不存在（v0.1 未单列 NOT_FOUND） |
| `E_BLOCKED_TEXT` | 422 | L1 文本闸命中：输入违规，根本不出图（#6） |
| `E_BLOCKED_IMG` | 422 | L2 图像闸命中后的下载/访问（#2；命中任务本身仍返回 200 + blocked） |
| `E_QUEUE_FULL` | 429 | 队列达到 `QUEUE_MAX`，立刻拒绝（#8） |
| `E_COMFY_DOWN` | 503 | 连不上 ComfyUI / ComfyUI 5xx / 等待结果超时 / 生成结果落盘失败 / 生成侧配置或内部错误（ADR-0004） |
| `E_REVIEW_DOWN` | 503 | 拿不到 Nudenet verdict，按 fail-closed 拒绝（#2；本票尚未消费 verdict） |
| `E_LLM_TIMEOUT` | 504 | 提示词改写或云端复核超时（#7） |
| `E_IMAGE_GONE` | 410 | 图片超过 `IMG_TTL_MIN`，展示与下载都失效（#4） |

> 内部错误（路由未捕获异常、worker 意外异常、图片落盘失败、运行期工作流模板错误）同样返回
> `E_COMFY_DOWN` 503：客户端只看 message 并按 503 重试，服务端靠日志区分——路由异常记
> 方法+路径与完整堆栈，worker 异常另带 `task_id`——从而分辨"ComfyUI 故障"与"代码 bug"。
> 为什么 v0.1 不新增 `E_INTERNAL`，见 ADR-0004。

## 2. 任务状态机

```
queued ──→ generating ──→ completed
                     ├──→ failed     （带 error 码）
                     └──→ blocked    （命中审核，图被占位图替换；#2）
```

## 3. 端点

### 3.1 `GET /api/health` — 健康检查

永远返回 200：服务活着就是 200，ComfyUI 是否可达只是一个字段，不改变状态码。

```json
{
  "status": "ok",
  "version": "0.1.0",
  "comfy": {"configured": true, "reachable": true, "detail": null}
}
```

`configured=false` 表示 `.env` 没有 `COMFY_BASE_URL`；`reachable=false` 时 `detail` 给出原因。

### 3.2 `GET /api/errors` — 错误码表

前端启动时拉一次，**不要在前端复制错误码枚举**。

```json
{
  "errors": [
    {"code": "E_BAD_REQUEST", "http_status": 400, "message": "请求参数不合法"}
  ]
}
```

### 3.3 `POST /api/generate` — 提交生成

请求（`extra="forbid"`：多余字段会被 400 拒绝）：

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `mode` | `"normal"` \| `"advanced"` | 否 | 默认 `normal`；改写逻辑在 #7 |
| `prompt` | string(1–2000) | 是 | 正向提示词 / 自然语言描述 |
| `negative_prompt` | string? | 否 | 用户负向词；强制负向词由服务端追加（#7） |
| `width` | int(64–1536)? | 否 | 空则用模板默认；白名单校验在 #3、#5 |
| `height` | int(64–1536)? | 否 | 同上 |
| `count` | int(1–4) | 否 | 默认 1；一次 batch 出完，不循环提交（#9） |
| `seed` | int≥0? | 否 | 空则用模板里的种子（#5 接管为随机） |

`model` 字段由 #3 接入模型清单时加入；本票的请求体还没有它，所以现在是"模板默认模型"。

响应 `202 Accepted`：

```json
{"task_id": "5f0c...", "status": "queued", "queue_position": 0}
```

`status` 是**提交时刻的实时状态**：worker 可能已经取走任务，此时会直接是 `generating`；
客户端只需拿 `task_id` 去轮询，不要假定一定是 `queued`。

### 3.4 `GET /api/tasks/{task_id}` — 轮询状态

```json
{
  "task_id": "5f0c...",
  "status": "completed",
  "queue_position": 0,
  "created_at": "2026-12-06T06:30:59Z",
  "degraded": false,
  "images": [
    {
      "index": 0,
      "url": "/api/tasks/5f0c.../images/0",
      "download_url": "/api/tasks/5f0c.../images/0/download",
      "blocked": false
    }
  ],
  "error": null
}
```

- `queue_position`：前方还有几个**仍在排队**的任务（正在生成的不算）。
- 失败时 `error = {"code": "...", "message": "..."}`，任务不会 500。
- 未知任务号 → `400 E_BAD_REQUEST`。
- `degraded` 由 #6 填值；`images[].blocked` 由 #2 填值，**`blocked=true` 时 `download_url` 为 `null`**。
  当前 L2 尚未接入，`blocked` 恒为 `false`。

### 3.5 `GET /api/tasks/{task_id}/images/{index}` — 展示图

`200`，`image/png`（#4 改成 WEBP 并加懒转码缓存）。图不存在或未生成 → `400 E_BAD_REQUEST`，
`blocked=true` → `422 E_BLOCKED_IMG`，TTL 到期后由 #4 改为 `410 E_IMAGE_GONE`。

### 3.6 `GET /api/tasks/{task_id}/images/{index}/download` — 下载 PNG 原件

`200`，`image/png` + `Content-Disposition: attachment; filename="drawrtai-<task>-<index>.png"`。
`blocked=true` 时同 3.5 返回 `422 E_BLOCKED_IMG`（§6：违规图不给下载）；TTL 语义同 3.5。

### 3.7 `GET /api/queue` — 队列概览

```json
{"waiting": 0, "running": false}
```

完整语义（上限拒绝、等待秒数、位置前移）由 #8 补齐。

### 3.8 规划中的端点（不实现，先占位）

| 端点 | 归属 | 语义 |
|---|---|---|
| `GET /api/models` | #3 | 六模型、四类型、分辨率白名单、默认参数、`paint_style` |

## 4. 内部契约：ComfyUI 侧

后端只与 `COMFY_BASE_URL` 指向的一个 ComfyUI 对话：

- `POST /prompt`：`{"prompt": <workflow>, "client_id": <task_id>}` → `{"prompt_id": "..."}`
- `GET /history/{prompt_id}`：未完成时 `{}`；完成时给出 `outputs`，其中 Nudenet 节点带
  `nudenet_verdict`（JSON 字符串数组，schema `drawrtai.nudenet.verdict/1`），保存节点带 `images`
- `GET /view?filename=&subfolder=&type=`：图片字节
- `GET /system_stats`：健康检查探测

判定字段形状见 issue #1。**本票不消费 `nudenet_verdict`**：L2 在 #2 落地，
届时"拿不到 verdict → `E_REVIEW_DOWN` fail-closed（ADR-0002）"才会生效；在此之前
`verdict_missing` 剧本的任务会正常完成，这是已知的中间态（`tests/test_e2e_fake.py` 有对应用例，
#2 接入时应把它改成断言失败）。
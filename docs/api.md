# DrawrtAI API 契约（v0.3 全量 + v0.4 词库）

本文件是前后端并行的**唯一契约**。代码里的可执行副本是 `app/models/api.py`（请求/响应模型）
与 `app/core/errors.py`（错误码）；服务起来后 `GET /docs` 是同一份东西的 OpenAPI 渲染。

> 改契约的顺序：先改本文件 → 再改 `app/models/api.py` 与 `app/core/errors.py` → 最后改实现与测试。
> `tests/test_errors.py` 会守住「本文件的错误码表 == 代码里的枚举」。

- 版本：v0.3.1（§1–§5 全量：§5.1 资产 / §5.2 投稿 / §5.3 作品墙（公开）/ §5.4 审批（管理员）/ §5.5 超分）；
  v0.4 词库参见 §6
- 基址：同源，路径前缀 `/api`
- 编码：请求与响应都是 `application/json`（图片端点除外）
- 账号与会话：v0.2 起（ADR-0006）。浏览器用 HttpOnly cookie `drawrtai_sid` 保持登录。
  **需要登录的端点**：`POST /api/generate`、队列与任务查询、按 id 取图 / 删图 / 看详情（§3.5 / §3.6 /
§3.6.2 / §3.6.5）、历史与收藏列表及收藏开关（§3.6.3 / §3.6.4）、§3.9 里除注册 / 登录 / 登出之外的
  账号端点，以及 §3.11 的消息端点。**匿名可用的端点**：`/api/health`、`/api/errors`、`/api/models`、
  `GET /api/lexicon/tags`（§6.1）、`POST /api/auth/register` / `login` / `logout`，以及静态页（含 `/censored.jpg`）。
  取图从 v0.2 起只认**属主**：别人的图与不存在的图回同一种 `404`。

## 1. 通用错误体

所有业务错误共用一种形状，`code` 是稳定的十五个错误码之一（v0.2 十三码 + v0.3 两码；ADR-0006 §2、
`docs/plans/v0.3-plan.md` §3）：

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
| `E_BAD_REQUEST` | 400 | 入参校验失败、任务号不存在（别人的任务号也回这个，不区分）；**词库管理员写入的空值 / 非法分类 / 重复 / 违禁词命中**同样用本码（§6）；**登录限流时同码返回 429**（见 §3.9） |
| `E_BLOCKED_TEXT` | 422 | L1 文本闸命中：生成侧输入违规，**任务根本不建**、不进生成阶段（#6）；v0.3 起**投稿的标题 / 描述**命中同一个闸也用本码——不进审批队列、不计投稿次数（ADR-0007 §3，#73 消费） |
| `E_QUEUE_FULL` | 429 | 队列达到 `QUEUE_MAX`，立刻拒绝（#8） |
| `E_COMFY_DOWN` | 503 | 连不上 ComfyUI / ComfyUI 5xx / 等待结果超时 / 生成结果落盘失败 / 展示图转码失败 / 生成侧配置或内部错误（ADR-0004） |
| `E_REVIEW_DOWN` | 503 | 拿不到 Nudenet verdict（缺失 / 看不懂 / 张数对不上），按 fail-closed 拒绝（#2、ADR-0002） |
| `E_LLM_TIMEOUT` | 504 | 提示词改写超时或拒答（#7）。**L1 云端复核超时不算这一类**：按"不可达"降级放行，见 `docs/moderation.md` |
| `E_IMAGE_GONE` | 410 | 行还在但像素已不可取回：未收藏、未入资产且超过保留期（墓碑窗口内恒定 410），或文件被清理 / 手工删除（ADR-0006 §5）；审批通过时审阅副本已不在也用它（#74） |
| `E_AUTH_REQUIRED` | 401 | 没登录或会话过期：需要登录的端点（生成、队列、任务查询、取图、账号） |
| `E_LOGIN_FAILED` | 401 | 邮箱或密码不正确；**不区分**这两种情况（ADR-0006 §2） |
| `E_ACCOUNT_FROZEN` | 403 | 冻结账号做写操作（生成、改昵称、改密码、收藏、删图、加入 / 移出资产）（ADR-0006 §6） |
| `E_FORBIDDEN` | 403 | 权限不足：非 admin 访问管理端点，或管理员审批自己的投稿。**属主不符不报 403**——与"不存在"同回 404，防枚举（ADR-0006 §4） |
| `E_NOT_FOUND` | 404 | 目标不存在或无权查看：按 id 取图时别人的图与不存在的图同回本码（归档图过期 404） |
| `E_EMAIL_TAKEN` | 409 | 邮箱已注册 |
| `E_ASSET_FULL` | 409 | 资产张数达到 `ASSET_MAX`（默认 200）：移出一张再加（v0.3，#71 消费） |
| `E_SUBMIT_LIMIT` | 409 | 待审投稿达 5 条、已通过作品达 20 条，同一资产已有在审 / 已上架，被拒 3 次锁定，或同一资产累计投稿次数（每次投稿都算，含撤回与下架后重投）到 `SUBMIT_ATTEMPT_MAX`（v0.3，#73 / #84 消费） |

> 内部错误（路由未捕获异常、worker 意外异常、图片落盘失败、运行期工作流模板错误）同样返回
> `E_COMFY_DOWN` 503：客户端只看 message 并按 503 重试，服务端靠日志区分——路由异常记
> 方法+路径与完整堆栈，worker 异常另带 `task_id`——从而分辨"ComfyUI 故障"与"代码 bug"。
> 为什么 v0.1 不新增 `E_INTERNAL`，见 ADR-0004。

## 2. 任务状态机

```
queued ──→ generating ──→ completed
                     ├──→ failed     （带 error 码）
                     └──→ blocked    （命中审核，展示位换成占位图、原图不下载；#2）
```

同一批次逐张判定：只要有一张命中，任务就是 `blocked`，未命中的图仍照常交付。
任务进入终态（`completed` / `failed` / `blocked`）后还会做一次 ComfyUI 侧清理（§4.1）；
清理失败只进日志，**不改变**这里的状态，也不会让已交付的图变成错误。

### 2.1 队列语义（#8）

v0.1 只有一个 worker：同一时刻最多一个任务在 `generating`，其余按提交顺序排队（ADR-0001）。

- **排队位置 `queue_position`**：前面还有几个**仍在排队**的任务。正在生成的那个不算"前方"，
  所以队首任务的 `queue_position` 是 0；一个任务完成、后面整体前移一位。
- **预计等待 `estimated_wait_s`**：一个粗略整数，回答"我还要等多久"。排队中 = 轮到自己开始
  （正在生成那张的剩余 + 前面每个排队任务的预计耗时）；生成中 = 这张预计还要多久出图；终态 = 0。
  每个任务按 `图数 × WAIT_PER_IMAGE_S` 估算（默认 15s/张，SDXL 1024/25 步实测值），
  v0.1 不区分模型与分辨率——所以它只是量级正确的粗略值，不要拿它做倒计时动画。
- **上限 `QUEUE_MAX`**（默认 10）：只数**排队中**的任务，正在生成的那个不占名额。达到上限后新的
  提交立刻 `429 E_QUEUE_FULL`，不入队、也不会产生任务号；队列腾出位置后重新接受。
- 位置与等待来自**同一次加锁采样**，两个数字不会来自两个瞬间。但两者量的不是一回事：
  正在生成的那张不占「前方」名额、却占时间，所以队首任务完全可能是「前方 0 个任务，约 12 秒」
  ——排队的人一个都没有，但 worker 还在忙别人的图。
- `estimated_wait_s` 是**粗略值**：按任务种类分别累加（#72）——出图按 `WAIT_PER_IMAGE_S`
  （默认 15s/张）× 图数，超分按 `WAIT_PER_UPSCALE_S`（默认 10s，1024→4096 实测值，一次只有一张）。
  不区分种类的话，10s 的超分会被报成 15s×N 的出图任务（ADR-0008 后果）。冷启动（多 5–15s）或更重的
  参数会让它偏离。估算被跑穿时给 0——**生成中**那张自然如此，**排在它后面的排队任务**也一样
  （前一张还没好，"还要等多久"无从得知）。0 的意思是"按估算早该好了"，不是"立刻完成"；页面在
  两种状态下都不报秒数。

## 3. 端点

### 3.1 `GET /api/health` — 健康检查

永远返回 200：服务活着就是 200，ComfyUI 是否可达只是一个字段，不改变状态码。

```json
{
  "status": "ok",
  "version": "0.3.1",
  "comfy": {"configured": true, "reachable": true, "detail": null},
  "moderation": {
    "builtin_entries": 11,
    "blocklist_entries": 0,
    "blocklist_loaded": false,
    "cloud_review_configured": false
  },
  "prompt": {"rewrite_configured": true, "model": "deepseek-v4.1-flash"}
}
```

`configured=false` 表示 `.env` 没有 `COMFY_BASE_URL`；`reachable=false` 时 `detail` 给出原因。

`moderation` 是 L1 文本闸的状态（#6）——**只报数量与开关，永不返回词条**：

| 字段 | 含义 |
|---|---|
| `builtin_entries` | 随代码走的内置最小规则集条数（永远 > 0） |
| `blocklist_entries` | 外部词表加载到的条数（`0` = 没填） |
| `blocklist_loaded` | 外部词表文件是否存在并成功解析 |
| `cloud_review_configured` | 云端复核是否配了 key（`false` = 没启用，不是降级） |

词表存在却解析不出词条、格式非法时**服务直接拒绝启动**：健康检查里不会出现"词表坏了但还在跑"。
词条内容、命中位置与命中原文一律不出现在本接口、日志或错误体里，详见 `docs/moderation.md`。

`prompt` 是普通模式改写这一路的状态（#7）：

| 字段 | 含义 |
|---|---|
| `rewrite_configured` | 是否配了 `DRAWRTAI_PROMPT_KEY`；`false` = 普通模式每次提交都会 `504`，高级模式不受影响 |
| `model` | 改写用的模型名（不是密钥） |

### 3.2 `GET /api/errors` — 错误码表

前端启动时拉一次，**不要在前端复制错误码枚举**。

```json
{
  "errors": [
    {"code": "E_BAD_REQUEST", "http_status": 400, "message": "请求参数不合法"}
  ]
}
```

### 3.3 `POST /api/generate` — 提交生成（需要登录，见 §3.9）

请求（`extra="forbid"`：多余字段会被 400 拒绝）：

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `mode` | `"normal"` \| `"advanced"` | 否 | 默认 `normal`；普通模式由云端改写提示词，高级模式原样使用用户提示词（#7） |
| `prompt` | string(1–2000) | 是 | 正向提示词 / 自然语言描述 |
| `negative_prompt` | string? | 否 | 用户负向词；两种模式都接受（普通模式接在写法模板的负向基座之后、模型改写的排词之前），页面仅在高级模式提供输入；不参与本地规则匹配，只在云端复核时成对送审；强制负向词由服务端追加（#7） |
| `model` | string(1–120)? | 否 | 模型名，取自 `GET /api/models`；空则用清单声明的 `default_model`（当前 Anima） |
| `width` | int(64–1536)? | 否 | 与 `height` 必须同时给或同时空；空则用该模型类型分辨率白名单的第一项 |
| `height` | int(64–1536)? | 否 | 同上 |
| `count` | int(1–4) | 否 | 默认 1；一次 batch 出完，不循环提交（#9） |
| `seed` | int(0–4294967295)? | 否 | 仅高级模式；留空则由服务端随机，显式给定则原样使用（同参数可复现） |
| `steps` | int(1–150)? | 否 | 采样步数；空则用该模型清单里的 `defaults.steps`（仅高级模式） |
| `cfg` | float(0–30)? | 否 | CFG；空则用清单默认值（仅高级模式） |
| `sampler_name` | string? | 否 | 八个精选采样器之一（`GET /api/models` 的 `samplers`）；空则用清单默认值（仅高级模式） |
| `scheduler` | string? | 否 | 九个调度器之一（`GET /api/models` 的 `schedulers`）；空则用清单默认值（仅高级模式） |
| `denoise` | float(0,1]? | 否 | 降噪；空则用清单默认值（仅高级模式） |

`model` 必须是 `docs/model.yaml` 里的模型名，未知名 → `400 E_BAD_REQUEST`。
尺寸规则按模式分档（#5）：

- `mode=normal`：`width`/`height` 必须是该模型类型 `resolutions` 白名单里的一对，否则 `400 E_BAD_REQUEST`。
- `mode=advanced`：允许自定义分辨率，只要求两条边都是 8 的倍数且落在 64–1536，**不受白名单限制**；
  这样用户才能做非标准构图，同时不会把 ComfyUI 的 latent 网格弄坏。
- 两种模式都要求 `width`/`height` 同时给或同时空。

`seed`/`steps`/`cfg`/`sampler_name`/`scheduler`/`denoise` 是高级模式字段：`mode=normal` 时只要出现
其中之一就 `400 E_BAD_REQUEST`（不静默忽略用户输入）。采样器与调度器不在精选列表里同样 `400`。
所有校验都在入队之前完成——非法组合不会创建任务、不会进 ComfyUI，也不会产生 500。
清单在启动时解析，解析失败服务拒绝启动（不进入“半可用”状态）；清单里写的默认采样器/调度器
不在精选列表里，也按清单错误拒绝启动。

**L1 文本闸在入队之前跑**（#6）：本地规则只扫 `prompt`（普通模式是改写前原文，高级模式是正面提示词）；
`negative_prompt` 不参与本地匹配，只在云端复核时作为 `<negative>` 段与正面提示词一起送审（#27）。
它排在模型名 / 分辨率校验**之前**——提示词一旦命中，换个模型名或尺寸也改不了"被拦"这个结论。

- 本地规则命中 → `422 E_BLOCKED_TEXT`，**任务不会创建**：响应体里没有 `task_id`，队列与 ComfyUI
  都看不到这次请求。`error.detail` 给出 `categories` 与规则 id，`message` 直接写清类别
  （例如"输入内容未通过文本审核（色情）"），用户改词即可重试。
- 云端纯文本复核判定违规 → 同样 `422 E_BLOCKED_TEXT`（类别由云端给出）。
- **平台自己拦下这次请求**（千问 MaaS 的 `400 data_inspection_failed`）→ `422 E_BLOCKED_TEXT`，
  `categories` 记 `other`：平台已经判过这段文本，不能当成"复核器不可用"放行。
- 云端复核**配了但不可达 / 超时 / 返回看不懂** → 放行，任务照常创建，之后在 3.4 的轮询响应里
  看到 `degraded=true`，同时留一条 warning 日志；本地规则仍然生效。`degraded` 的原因码有
  `timeout` / `unreachable` / `http_error` / `bad_response` / `auth_error`——最后一个（key 失效）
  记 ERROR 级别：那是配置问题，不是网络抖动。
- **没配**云端复核 key 不算降级：`degraded` 保持 `false`，`/api/health` 的
  `moderation.cloud_review_configured=false` 说明它没启用。

命中的词条与命中的原文片段永不进响应与日志：日志只有 `prompt_fp`（提示词 sha256 前 12 位、
`l1 blocked` / `l1 degraded` 标记）、类别与规则 id。

**普通模式的提示词改写**（#7）在 L1 通过之后、入队之前同步跑一次：

- 按所选模型**类型**的写法模板（`docs/model.yaml` 的 `prompt_template`）把用户那句话交给云端
  LLM，拿回 `{positive, negative}`；四套模板见 `app/services/prompt.py`。Anima 是 Danbooru 风格：
  服务端确定性地加 score 前缀，负向基座固定排斥 `realistic / photorealistic / 3d / cgi`。
- 改写产物**不回填 `request`、不再进 L1**（`docs/moderation.md` §7）：L1 只对用户原文负责，
  改写可能放大的部分由 L2 图像闸兜底。
- 强制负向词 `nsfw, nude, naked, explicit, gore, blood, guro` 由服务端追加在负向词最前面，
  **两种模式都追加**、**永不展示**、用户覆盖不掉（用户自己写一遍只会被去重）。
- 失败（超时 / 不可达 / 拒答 / 返回看不懂）→ `504 E_LLM_TIMEOUT`，**任务不会创建**，
  绝不静默退回原始输入；`error.detail.reason` 给出原因码
  （`timeout` / `unreachable` / `http_error` / `bad_response` / `rejected` / `auth_error`）。
  没配 `DRAWRTAI_PROMPT_KEY` 时普通模式同样 504，`reason` 为 `unconfigured`（高级模式不受影响）。
- 改写调用被平台拦下（`400 data_inspection_failed`）算**改写失败** → `504`、`reason=rejected`，
  不是 `422 E_BLOCKED_TEXT`：上面那条 422 规则说的是 **L1 复核调用**自己被平台拦下（那时平台
  已经判过这段文本）；改写这一路的问题是"拿不出可用提示词"，任务同样不创建。
  实际部署里这类文本通常先在 L1 就被 422 拦掉，这里只是不让它退化成"用原文出图"。
- 日志只有 `rewrite ok task=… template=… prompt_fp=…` 与失败原因码，没有提示词原文。

响应 `202 Accepted`（`rewritten` 是普通模式的改写结果，仅供页面只读展示；高级模式为 `null`）：

```json
{
  "task_id": "5f0c...",
  "status": "queued",
  "queue_position": 2,
  "estimated_wait_s": 30,
  "rewritten": {
    "positive": "masterpiece, best quality, score_9, 1girl, reading, library",
    "negative": "worst quality, low quality, realistic, photorealistic, 3d, cgi"
  }
}
```

`rewritten.positive` 是**真正送进工作流**的正向提示词（已带写法模板的画质前缀）；
`rewritten.negative` 是**展示用**的负向提示词（写法模板的负向基座 + 用户自己写的 +
模型改写出来的），**不含**强制负向词：实际发给 ComfyUI 的是
`compose_negative(rewritten.negative)`，那七个词永远拼在它前面。也就是说
`rewritten.negative` 是"发送串去掉前缀"——别把它当成最终值直接拿去调用。

同一份 `rewritten` 也出现在 3.4 的任务查询响应里（同一个任务字段，不是两套数据）；
页面以任务响应为准，所以刷新后仍能看到这次改写的正/负提示词（#35）。

`status` 是**提交时刻的实时状态**：worker 可能已经取走任务，此时会直接是 `generating`；
客户端只需拿 `task_id` 去轮询，不要假定一定是 `queued`。
排队位置与预计等待的语义见 §2.1；队列已满时不会走到这里，而是 `429 E_QUEUE_FULL`。
队列判定排在改写**之前**（锁外一次只读探针 + 入队锁内再判一次）：满队列的提交既不会发起
一次改写，也不会把原因错报成 `E_LLM_TIMEOUT`。

### 3.4 `GET /api/tasks/{task_id}` — 轮询状态（需要登录）

```json
{
  "task_id": "5f0c...",
  "status": "completed",
  "kind": "normal",
  "queue_position": 0,
  "estimated_wait_s": 0,
  "created_at": "2026-12-06T06:30:59Z",
  "degraded": false,
  "rewritten": {
    "positive": "masterpiece, best quality, score_9, 1girl, reading, library",
    "negative": "worst quality, low quality, realistic, photorealistic, 3d, cgi"
  },
  "images": [
    {
      "id": 128,
      "ordinal": 0,
      "url": "/api/images/128",
      "download_url": "/api/images/128/download",
      "blocked": false,
      "upscalable": true
    }
  ],
  "error": null
}
```

- 未登录 / 会话过期 → `401 E_AUTH_REQUIRED`。
- `kind`（#72）：`normal` = 出图任务，`upscale` = 4 倍超分任务（见 §5.5）。超分任务同样走本端点，
  `images` 里只有一张（产物），页面按 `kind` 把它说成「超分结果」而不是「第 1 张」。
- `queue_position` / `estimated_wait_s`：语义见 §2.1；终态时两者都是 0。
- 失败时 `error = {"code": "...", "message": "..."}`，任务不会 500。
- 未知任务号，**以及别人的任务号** → 同一种 `400 E_BAD_REQUEST`：不靠状态码区分"这个号存不存在"
  （任务号是随机的，但它是否存在本身也是信息）。
- `degraded`（#6）：L1 云端复核配了但那次不可用（不可达 / 超时 / 返回看不懂）→ `true`；
  没配 key 不算降级，保持 `false`。
- `rewritten`（#35）：普通模式的改写结果，与 3.3 提交响应里的**同一份**（同一个任务字段，
  不重算、不改写）；高级模式（不做改写）为 `null`。字段缺失或为 `null` 都按"没有可展示的
  改写结果"处理即可，不是错误（旧版服务端不会带这个字段）。改写本身没有"降级"状态——
  拿不到改写结果就 `504`、任务不创建（#7），任务级的 `degraded` 说的是 L1 云端复核。
  页面刷新后靠本字段恢复只读展示：服务端不保证提交响应还在手里，任务响应才是可重复读取的那一份。
- `images[]` 的字段（#48）：
  - `id`：`image` 表主键（整数），也是取图凭据；**命中审核的图为 `null`**（没有行、没有 id）。
  - `ordinal`：该任务内的原始序号（0 起）。命中图不交付，但它的序号仍然占位。
  - `url` / `download_url`：按 `id` 拼出来的取图地址；命中图 `url` 指向 `/censored.jpg`、
    `download_url` 为 `null`。
  - `upscalable`（#72）：能不能对这张图发起 4 倍超分；命中图为 `false`，超分产物也是 `false`
    （ADR-0008 决定 4：产物没有超分入口）。页面据此决定「超分 4 倍」按钮的显隐，不自己推导。
  - 页面按 **`(ordinal, id)`** 全序渲染：一批 4 张、其中 1 张被拦时，每条结果也能唯一对上一个位置。
- 命中审核的图不落库、不落盘（§6），也没有 id；拿任务号拼 v0.1 的旧取图路由只会得到 404
  （那两条路由已随本版删除）。

### 3.5 `GET /api/images/{id}` — 展示图（需要登录）

`200`，`image/webp`。只认**属主**；展示图在落库时预热，缓存缺失 / 损坏时按需从原件重建。

- 未登录 / 会话过期 → `401 E_AUTH_REQUIRED`；
- 没有这个 id、或者这张图不是你的 → `404 E_NOT_FOUND`（两种情形同形，防枚举，ADR-0006 §4）；
- **未收藏、未入资产且超过保留期**（默认 7 天，`DRAWRTAI_IMAGE_RETENTION_DAYS`）→ `410 E_IMAGE_GONE`；
  行还在（墓碑），文件由清理线程删掉并清空正负提示词——**判定看行、不看文件**，所以墓碑窗口内
  连续两次请求恒定 410，不会一次 410 一次 404；已入资产（§5.1）与已收藏一样免除保留期；
- 行还在但文件已不在（被清理 / 手工删除）→ 同样 `410 E_IMAGE_GONE`；
- **墓碑期满**（`created_at + 2 × 保留期 < now`，默认 14 天）后由清理线程**整行硬删**；硬删之后
  → `404 E_NOT_FOUND`（与"这张图从来不存在"同形）。在清理线程扫到之前行还在，仍然回 410；
- 本机转码失败（文件损坏 / IO 错误）→ `503 E_COMFY_DOWN`（八码里没有"内部错误"，见 ADR-0004；
  异常类型只进日志，不进响应体）。

命中审核的图**没有行也没有 id**（§6）：展示位由任务响应的 `images[].url` 指向 `/censored.jpg`
（`static/` 下的静态占位图，`200 image/jpeg`）；按 id 取图永远查不到它，只会 404。

v0.1 的 `/api/tasks/{task_id}/images/{i}` 与 `.../download` 两条路由**已删除**（ADR-0006 §4）。

### 3.6 `GET /api/images/{id}/download` — 下载 PNG 原件（需要登录）

`200`，`image/png` + `Content-Disposition: attachment; filename="drawrtai-<id>.png"`。
下载的永远是 ComfyUI 给出的 PNG 原件，不经过展示图的转码。状态码语义同 3.5
（`401` / `404` / `410` / `503`）。

### 3.6.1 图片文件与展示图缓存（#4、#48）

- 通过 L2 的每张图 = `image` 表一行 + 两个文件：原件 `var/images/<id>.png`（下载图，也是
  ComfyUI 给的字节）与展示图 `var/cache/<id>.webp`（落库时从原件转码，缓存缺失/损坏时按需重建）。
  派生文件与原件分开放，是为了让「命中图不落盘」的断言始终只盯 `var/images/`。
- **展示图长边不超过 2048**（#72）：普通出图本来就 ≤1536，不受影响；超分产物的原件是 4096，
  展示面不该背这个量，所以 `var/cache/` 里那一份会被缩到长边 2048，下载仍是原件
  （`GET /api/images/{id}/download`）。判据写成"长边"而不是"只有 upscale 才缩"，
  是为了不让展示图的规格取决于这张图是怎么来的。
- **行与文件同生共死**：worker 先入库拿到 id 再按 id 落盘；落盘失败就回滚行并删掉已写的文件。
  一批里任何一张取回失败或判定不可信，整批都不留行与文件（ADR-0002 的 fail-closed）。
  展示图是派生物：转码失败只降级成一条 warning，不把一次成功的生成变成错误。
- 命中审核的图**不建行、不落盘**，所以没有 id，也没有能取回它的入口（AGENTS §6）。
- 保留期、墓碑与清理口径见 ADR-0006 §5，由 #49 落地、#71 扩成"未收藏**且未入资产**"：
  未收藏且未入资产的图满一个保留期（默认 7 天）取图立刻 410
  （行留作墓碑），清理线程删文件并清空正负提示词；再过一个同样长的墓碑期（合计 `2 × 保留期`，默认 14 天）
  整行硬删，之后 404。已收藏与已入资产（§5.1）的图两段都跳过。启动时把 `data_dir/images/**`、
  `data_dir/cache/**` 里不在库的无主文件移到 `data_dir/quarantine/`（v0.1 遗留 / `.part` 残片；
  不直接删除，见 ADR-0006 2026-12-30 修订），日志只记数量。
- 取图在锁内读完字节再返回（不把路径交给 `FileResponse` 延迟打开），删除 / 清理动作无法在
  响应生成前把文件删掉：过期或被清理只会得到 `410`，不会是 `503`。
- `410` 与 `404` 的分工：`404` = 没有这张图或不是你的（含墓碑期满）；`410` = 行还在、像素已不在
  （过期或文件被清）。前端文案据此区分「已过期」与「不存在或无权查看」。

### 3.6.2 `DELETE /api/images/{id}` — 删除图片（需要登录）

`204`，无响应体。用户明确要求销毁自己的图：**立刻**删行 + 两个文件，之后按 id 取图只有
`404 E_NOT_FOUND`（不打墓碑，与"过期"区分，ADR-0006 §5）。这是全项目**唯一**的单图删除入口
（注销账号时的批量删图走 §3.9 的 `POST /api/account/delete`）：过期图由清理线程按保留期处理，不经过这里。

- 未登录 / 会话过期 → `401 E_AUTH_REQUIRED`；
- 冻结账号 → `403 E_ACCOUNT_FROZEN`（ADR-0006 §6 的只读清单含"删除图片"）；
- 没有这个 id、或不是你的 → `404 E_NOT_FOUND`（同形，防枚举）；
- 已经硬删掉的 id 再删一次 → 仍然 `404`（幂等，不报 500）；
- 过期的图（行还在墓碑里）一样能删，不需要先等清理：行与文件立刻没，`204`；
- 删文件是 best-effort：行一定删掉；文件删不掉只记一条 warning，启动清理会把无主文件收走
  （那时行已经没了，取图只会 404）。
- 删图会连带摘掉它的资产标记（§5.1）：`asset` 行不能指向一张不存在的图（外键级联）。

### 3.6.3 `GET /api/images` — 我的图片列表（需要登录，#50）

`200`，查询参数：

| 参数 | 默认 | 说明 |
|---|---|---|
| `scope` | `history` | `history` = 历史（未过期的未收藏图 + 全部收藏图）；`favorites` = 只含收藏图。别的值 → `400 E_BAD_REQUEST` |
| `limit` | `30` | 1–100；越界 → `400 E_BAD_REQUEST` |
| `before` | 无 | 上一页返回的 `next_cursor`（图片 id）；不带 = 第一页。`< 1` → `400 E_BAD_REQUEST` |

```json
{
  "images": [
    {
      "id": 128,
      "url": "/api/images/128",
      "download_url": "/api/images/128/download",
      "created_at": "2026-12-10T09:05:00",
      "favorited": false,
      "in_asset": false,
      "width": 1024,
      "height": 1024,
      "model_name": "Anima_base-v1.0",
      "upscalable": true
    }
  ],
  "next_cursor": 97
}
```

- **最新在前**：按图片 id 倒序（id 随入库递增），`before` 翻页不重不漏。
- `next_cursor` 是本页最后一条的 id；`null` 表示没有更多。
- 卡片字段与 §3.3 的 `images[]` 同源（`url` / `download_url` 由 id 拼），另外带上 `created_at`、
  尺寸、模型名、`favorited`、`in_asset`（这张图是否在资产里，§5.1）与 `upscalable`（#72），
  页面据此渲染历史/收藏与「加入资产」按钮状态，不自己拼取图地址。
  `upscalable` 与 §3.4 同义：超分产物的卡片也是 `false`（没有第二个超分入口）。
- 卡片**不含**提示词与采样参数：详情与「复用参数」见 §3.6.5（#52）。
- **历史只列"现在还能看"的图**：未收藏、未入资产且超过保留期的行是墓碑（§3.6），列出来只会是 410，
  所以不进列表；收藏图**永不因保留期过期**，`favorited=true` 的一直在；已入资产的图同理
  （`in_asset=true` 的一直在）。
- 未登录 / 会话过期 → `401 E_AUTH_REQUIRED`；冻结账号**可以读**（ADR-0006 §6 只拦写）。
- 每页的图都属于当前账号：拿别人的 id 做 `before` 只会得到空页，不泄露存在性。

### 3.6.4 `PUT|DELETE /api/images/{id}/favorite` — 收藏开关（需要登录，#50）

`PUT` = 收藏，`DELETE` = 取消收藏；都返回 `200 {"image": <同 3.6.3 的卡片>}`。**幂等**：同一状态
重复调用成功，响应不变；`favorited_at` 只记录"收藏过"，**不参与保留期判定**，`created_at` 永远不变。
**过期优先**：未收藏、未入资产且已过保留期的图，`PUT` 与 `DELETE` 都回 `410`，幂等不适用于这一种。

- 未登录 / 会话过期 → `401 E_AUTH_REQUIRED`；
- 冻结账号 → `403 E_ACCOUNT_FROZEN`（收藏属于写操作）；
- 没有这个 id、或不是你的 → `404 E_NOT_FOUND`（同形，防枚举）；
- 未收藏、未入资产且已过保留期的图 → `410 E_IMAGE_GONE`（墓碑不复活；收藏要先在过期前做）。
- 收藏是"保留期豁免"的两个开关之一（另一个是资产，§5.1）：`favorited=true` 的图清理线程不删文件、
  不硬删行；取消收藏后保留期仍**从原 `created_at` 起算**（取消动作不重置保留期），已经过期就
  立刻 `410`——除非这张图同时还在资产里。

### 3.6.5 `GET /api/images/{id}/detail` — 图片详情与生成参数（需要登录，#52）

`200`，返回详情弹窗要用的全部字段：

```json
{
  "image": {
    "id": 128,
    "url": "/api/images/128",
    "download_url": "/api/images/128/download",
    "created_at": "2026-12-10T09:05:00",
    "favorited": false,
    "in_asset": false,
    "width": 1024,
    "height": 1024,
    "model": "Anima_base-v1.0",
    "model_name": "Anima_base-v1.0",
    "prompt": "masterpiece, best quality, score_9, 1girl, reading, library",
    "negative_prompt": "worst quality, low quality, realistic, photorealistic, 3d, cgi",
    "steps": 25,
    "cfg": 4.5,
    "sampler": "euler_ancestral",
    "scheduler": "normal",
    "denoise": 1.0,
    "seed": 123456789,
    "mode": "normal",
    "upscalable": true,
    "upscale_image_id": null
  }
}
```

- 字段就是 `image` 表的显式生成元数据（ADR-0006 §8）：模型、正负提示词、steps、cfg、sampler、
  scheduler、denoise、seed、尺寸、mode。页面据此渲染详情弹窗，并做「复用参数」。
- `prompt` / `negative_prompt` 是**用户可见的那份**：普通模式是改写产物，高级模式是用户原文；
  **不含**服务端强制负向词（`MANDATORY_NEGATIVES` 只在生成时拼进发送串），所以详情里拿不到那七个词。
- `model` 是提交时的模型 key（回填模型下拉框用），`model_name` 是展示名；两者当前同值、语义不同。
- `url` / `download_url` 与 §3.3 / §3.6.3 同源，不另拼一套：「放大图」直接用 `url`（**展示图**，
  尺寸见 §3.6.1：普通图是原尺寸，超分产物长边被缩到 2048），「查看原图」打开 `download_url`
  （PNG 原件；超分产物就是 4096 那张）。
- 归属与过期判定与 §3.5 一致：未登录 / 会话过期 → `401 E_AUTH_REQUIRED`；冻结账号**可以读**
  （ADR-0006 §6 只拦写）；没有这个 id、或不是你的 → `404 E_NOT_FOUND`（同形，防枚举）；
  未收藏、未入资产且已过保留期 → `410 E_IMAGE_GONE`；行还在但原件被清理 / 手工删掉 → 同样 `410`；
  墓碑期满硬删之后 → `404`。详情不转码，所以不会出现 §3.5 的 `503`。
- `in_asset` 表示这张图现在在资产里（§5.1），详情弹窗据此显示「已在资产」而不是「加入资产」。
- 命中审核的图没有行、也没有 id（§6），所以按 id 取详情永远 404；任务结果页也不会给它入口。
- `upscalable` / `upscale_image_id`（#72）：前者表示能不能对这张图发起超分（超分产物为 `false`），
  后者是**已经存在的产物 id**（还没超分过为 `null`）。有产物时页面的主要动作从「超分 4 倍」变成
  「查看超分产物」，不再提交一次（服务端幂等兜底见 §5.5）。

### 3.7 `GET /api/queue` — 队列概览（需要登录）

```json
{"waiting": 0, "running": false}
```

`waiting` 是**排队中**的任务数（不含正在生成的那个），`running` 表示此刻是否有任务在生成。
概览是全站的，不按属主过滤；未登录 / 会话过期 → `401 E_AUTH_REQUIRED`。
它只是概览：某个任务的排队位置与预计等待在 `GET /api/tasks/{task_id}` 里（§3.4、§2.1），
上限拒绝也发生在 `POST /api/generate`（§3.3），本端点不承担那两件事。

### 3.8 `GET /api/models` — 模型清单

`200`，按 `docs/model.yaml` 的类型顺序返回；类型内模型顺序同清单：

```json
{
  "samplers": ["euler", "euler_ancestral", "dpm_2", "dpm_2_ancestral",
               "dpmpp_2s_ancestral", "dpmpp_2m", "dpmpp_2m_sde", "dpmpp_3m_sde"],
  "schedulers": ["normal", "karras", "exponential", "sgm_uniform", "simple",
                 "ddim_uniform", "beta", "linear_quadratic", "kl_optimal"],
  "types": [
    {
      "type": "Anima",
      "resolutions": [{"width": 1024, "height": 1024}],
      "models": [
        {
          "name": "Anima_base-v1.0",
          "paint_style": "anim",
          "web_url": "https://civitai.red/models/2458426/anima",
          "defaults": {
            "steps": 25,
            "cfg": 6.0,
            "sampler_name": "euler_ancestral",
            "scheduler": "normal",
            "denoise": 1.0
          }
        }
      ]
    }
  ]
}
```

- `samplers` / `schedulers` 是高级模式的两个枚举（各 8 / 9 个，ComfyUI 0.45.6 的合法值），
  前端据此渲染下拉框，**不要在前端另抄一份**；提交时不在其中的名字会被 `400` 拒绝。
- 当前清单是 4 个类型、6 个模型；前端据此渲染“类型 → 模型 → 分辨率”三级选择。
- 分辨率列表就是 `mode=normal` 的白名单；`defaults` 在提交时覆盖模板里的残留值，
  也是高级模式留空字段的默认值（步数/CFG/采样器/调度器/降噪）。
- 清单路径可用 `DRAWRTAI_MODEL_MANIFEST` 覆盖（测试用虚构清单）；格式见 `docs/model.yaml` 顶部注释，YAML 非法即拒绝启动。
- 每个类型还有一个 `prompt_template`（#7）：普通模式改写用哪套写法模板。它**不在本接口返回**
  （前端不用管），但写错名字或漏写在启动时就拒绝启动——普通模式整条路会走不通。

### 3.9 账号与会话（v0.2，#47）

会话靠 HttpOnly cookie `drawrtai_sid`，前端**看不到也读不到** token；`/api/auth/me` 是页面
判断"有没有登录"的唯一入口。§3.9 各端点响应里的用户对象同形（管理端的账号对象字段更多，见 §3.10）：

```json
{
  "user": {
    "id": 12,
    "email": "someone@example.com",
    "nickname": "someone",
    "role": "user",
    "status": "active",
    "frozen_reason": null
  }
}
```

`frozen_reason` 只对**本人**返回：冻结后用户页顶部直接显示这句话（#51），解冻后恢复 `null`。

| 端点 | 成功 | 说明 |
|---|---|---|
| `POST /api/auth/register` | `201` | 体：`{email, password, nickname?}`。邮箱转小写去空白、8–64 字符且 UTF-8 ≤ 72 字节；**注册成功即登录**（下发 cookie）。重复邮箱 → `409 E_EMAIL_TAKEN` |
| `POST /api/auth/login` | `200` | 体：`{email, password}`。失败一律 `401 E_LOGIN_FAILED`（不区分邮箱不存在与密码错）；同 IP + 邮箱 5 分钟内 10 次失败后 `429 E_BAD_REQUEST` |
| `POST /api/auth/logout` | `204` | 幂等：没带 cookie 也返回 204；同时删会话行与 cookie |
| `GET /api/auth/me` | `200` | 没登录 / 会话过期 → `401 E_AUTH_REQUIRED` |
| `PATCH /api/account` | `200` | 体：`{nickname}`（1–50 字符，服务端去首尾空白）。冻结 → `403 E_ACCOUNT_FROZEN` |
| `POST /api/account/password` | `204` | 体：`{current_password, new_password}`。旧密码错 → `401 E_LOGIN_FAILED`；成功后删掉该用户**其它**会话，当前会话保留 |
| `POST /api/account/delete` | `204` | 体：`{password, confirmation}`，`confirmation` 去首尾空白后必须是「删除」。硬删用户行、图片行与文件、会话、消息（外键级联 + 应用删文件），同时清 cookie；之后同邮箱可重新注册。确认词不对 → `400 E_BAD_REQUEST`；密码不对 → `401 E_LOGIN_FAILED`。**冻结账号也能注销**（ADR-0006 §6） |

会话有效期 7 天，**滑动**：每次通过鉴权的请求都把它推到 `now + 7 天`（库里的 `expires_at` 与
浏览器 cookie 的 `max-age` 一起滑动）。**例外**：公开读取端点（`GET /api/works`、`GET /api/works/{id}`、
`GET /api/works/{id}/image`）只校验会话、**不续期**——这是三端共用的读路径，看作品墙不该替别人
延长登录；属主与管理员看到追溯字段时同样不续期，只有登录、`/api/auth/me`、写操作等鉴权路径才滑动。
`/api/generate` 需要登录：未登录 `401 E_AUTH_REQUIRED`，冻结账号 `403 E_ACCOUNT_FROZEN`；L1 文本闸
仍然在入队之前跑。

管理员登录后前端直接落到 `/admin.html`（普通用户留在文生图页）；这是页面行为，不是接口契约。

### 3.10 管理端（v0.2，#51）

所有 `/api/admin/*` 都要求 `role=admin` **且**账号未被冻结：

| 情况 | 响应 |
|---|---|
| 未登录 / 会话过期 | `401 E_AUTH_REQUIRED` |
| 已登录但不是管理员 | `403 E_FORBIDDEN` |
| 是管理员但账号被冻结 | `403 E_ACCOUNT_FROZEN` |

管理端响应**只有账号字段**：没有密码哈希、没有会话 token、没有图片、没有提示词（ADR-0006 §6）。
管理页是 `/admin.html`：管理员登录时由前端直接跳转，管理员登录后导航条也显示「后台」入口；
游客与普通用户的导航条**不出现**后台入口；用户页的**页面主体**同样没有管理入口。
一个用户对象同形：

```json
{
  "user": {
    "id": 8,
    "email": "bad@example.com",
    "nickname": "坏",
    "role": "user",
    "status": "frozen",
    "frozen_reason": "发布违规内容",
    "frozen_at": "2026-12-10T09:05:00",
    "created_at": "2026-12-09T01:02:03",
    "last_login_at": "2026-12-10T08:00:00"
  }
}
```

| 端点 | 成功 | 说明 |
|---|---|---|
| `GET /api/admin/users` | `200` | 查询参数 `page`（≥1，默认 1）、`page_size`（1–100，默认 20）；返回 `{users, total, page, page_size}`，按注册时间倒序。参数越界 → `400 E_BAD_REQUEST` |
| `POST /api/admin/users/{id}/freeze` | `200` | 体：`{reason}`（1–200 字，服务端去首尾空白）。成功返回 `{user}`，`status=frozen`。冻结会**立即撤销该用户的全部会话**，并写一条消息（`kind=frozen`，正文含原因） |
| `POST /api/admin/users/{id}/unfreeze` | `200` | 无请求体。成功返回 `{user}`，`status=active`，`frozen_reason` / `frozen_at` 清空；写一条消息（`kind=unfrozen`，正文带**原冻结原因**）。被撤销的会话不会复活，用户需重新登录 |

冻结/解冻的拒绝口径：

| 情况 | 响应 |
|---|---|
| 目标不存在 | `404 E_NOT_FOUND` |
| 冻结原因为空 / 只有空白 / 超过 200 字 | `400 E_BAD_REQUEST` |
| 冻结或解冻**自己** | `400 E_BAD_REQUEST` |
| 目标已经是冻结状态（再次冻结） | `400 E_BAD_REQUEST` |
| 目标没有被冻结（解冻） | `400 E_BAD_REQUEST` |

冻结只拦**写**：读、登出、**注销**仍可用。注销走 §3.9 的 `POST /api/account/delete`（#49 已落地），
它依赖 `AccountDep`（而不是 `ActiveAccountDep`），所以冻结用户不会被 `E_ACCOUNT_FROZEN` 误拦；
`tests/test_admin_api.py` 里有「冻结账号仍能注销」的集成测试。

管理员账号只能由运维在服务器上建（没有注册管理员的 HTTP 入口）：

```powershell
.\.venv\Scripts\python.exe scripts\create_admin.py
```

脚本交互输入邮箱与密码（不回显、要输两次）；已有邮箱一律拒绝，**不会**静默把普通用户提权。

### 3.11 消息（v0.2，#53；v0.3 增加审批结果）

消息有三种：`frozen` / `unfrozen`，由管理员冻结 / 解冻**自动**产生（§3.10）；`work_review`
（v0.3），由投稿审批的通过 / 拒绝 / 下架自动产生。没有人工群发、也没有用户创建入口；
**不提供删除或清空**——账号存续期间永久保留，注销时随用户行级联删除（§3.9）。
`work_review` 的正文自带**审批人昵称 + UTC 时间 +（拒绝时）理由**（#86）：被拒的投稿没有作品行，
源图删掉之后，这条消息就是它唯一能回答「谁、何时、为什么」的地方。

三个端点都要求登录。**被冻结的账号仍可读、可标已读**（ADR-0006 §6 的"只读"包含消息）：
读消息不是写内容，否则用户永远看不到自己被冻结的原因。游客 → `401 E_AUTH_REQUIRED`。

| 端点 | 成功 | 说明 |
|---|---|---|
| `GET /api/messages` | `200` | 返回 `{messages, unread}`；`messages` **最新在前**、不分页。每条是 `{id, kind, body, submission_id, work_id, created_at, read_at}`：`kind` 为 `frozen` / `unfrozen` / `work_review`，`read_at` 为 `null` 表示未读；`submission_id` / `work_id` 是跳转用的列，**`body` 不承载 id**（ADR-0006 §7 / ADR-0007 §8），其余消息这两列为 `null` |
| `GET /api/messages/unread` | `200` | 返回 `{unread}`；导航角标用它，口径与列表响应里的 `unread` 相同。角标只要一个数字，不该为了数字把消息正文（含冻结原因）拉到每个页面 |
| `POST /api/messages/read` | `200` | 体：`{ids: [int]}`，`ids` 最多 1000 个（1001 个 → `400 E_BAD_REQUEST`）。把**这些 id 里属于当前用户且尚未读**的消息标成已读，返回**剩余**未读数（`{unread}`）。页面传列表里刚渲染过的 id，因此列表之后新到的消息不会被吞掉；别人的 id 不生效，已读的 id 是 no-op，空数组也返回 200 |

冻结消息的正文包含管理员填写的原因；解冻消息的正文带**原冻结原因**（解冻接口没有 reason 参数，
原因取自被清掉的 `frozen_reason`）。时间与其它端点一样是 naive UTC（ADR-0006 §5），页面按浏览器时区展示。

打开用户页的消息面板 = `GET /api/messages` + `POST /api/messages/read`（页面行为，不是接口契约）：
先渲染列表，再把刚渲染的 id 标已读，导航角标用响应里的剩余未读数刷新。

## 4. 内部契约：ComfyUI 侧

后端只与 `COMFY_BASE_URL` 指向的一个 ComfyUI 对话：

- `POST /prompt`：`{"prompt": <workflow>, "client_id": <task_id>}` → `{"prompt_id": "..."}`
- `GET /history/{prompt_id}`：未完成时 `{}`；完成时给出 `outputs`，其中 Nudenet 节点带
  `nudenet_verdict`（JSON 字符串数组，schema `drawrtai.nudenet.verdict/1`），保存节点带 `images`
- `GET /view?filename=&subfolder=&type=`：图片字节
- `GET /system_stats`：健康检查探测
- `POST /upload/image`（#72）：multipart，字段 `image` + `overwrite=true` + `type=input` →
  `{"name": "...", "subfolder": "", "type": "input"}`。**超分是唯一"后端把图推给 ComfyUI"的方向**：
  它的输入必须位于 ComfyUI 的 input 目录，而后端的图在 `var/images/` 里。详见 §4.2。

判定字段形状见 issue #1。L2 只认这条结构化 verdict，判读实现在 `app/services/review.py`：

- 工作流里必须恰好有一个 `ApplyNudenet` 节点，且 history 里带 `nudenet_verdict`。缺节点、
  缺输出、JSON 解析失败、`schema` 不是 `drawrtai.nudenet.verdict/1`、图片序号缺失或重复、
  覆盖张数与实际出图数对不上——一律任务失败并返回 `E_REVIEW_DOWN`（fail-closed，ADR-0002）。
- `blocked=true` 的图**不下载、不落盘、不入库**：磁盘上不会出现被判违规的像素，库里也没有行；
  展示位用静态占位图 `/censored.jpg`，按 id 取图查不到它（只会 404）。
- 日志只记 `task_id + 序号 + max_score + 检出标签`，不记提示词、不记图片；命中图从未被取回，
  因此没有 sha256 可记。

### 4.1 任务结束后的 ComfyUI 侧清理（#10）

每个任务进入终态（`completed` / `failed` / `blocked` 三种结局都算）后，后端都会清掉它在
ComfyUI 侧留下的东西：

- **输出图片**：按 `/history` 给出的文件名精确删除，再用保存节点的 `filename_prefix`
  （`drawrtai_<task_id>`）兜底；只在 `COMFY_OUTPUT_DIR` 指向 ComfyUI 的 `--output-directory`
  时生效。命中的图在 ComfyUI 侧也被 CENSORED 卡替换过，同样是残渣，一样要清。
- **`/history` 条目**：`POST /history {"delete": [prompt_id]}`。它带着提示词明文，必须删。
- **best-effort**：清理排在任务终态之后，删不掉只记一条
  `comfy cleanup degraded task=… files_failed=… history_failed=…` warning；
  用户该拿的图早就在 `var/` 里了，取图不受影响（AC：清理失败不阻塞交付）。
- 动手删文件而不是"指望 ComfyUI 自己清"，是因为 ComfyUI 没有删除输出文件的 HTTP 接口；
  取舍与代价见 `docs/adr/0005-comfy-artifact-cleanup.md`。没配 `COMFY_OUTPUT_DIR` 时只清 history，
  **不把"没配"记为失败**。

清理的单元测试盯的是外部副作用：假 ComfyUI 真的往临时 output 目录写图，三种结局跑完后那里必须为空；
删不掉时任务仍 `completed`、取图仍 `200`。真机冒烟（`@pytest.mark.gpu`）只断言 history 被删——
输出文件能不能删取决于运行环境对该目录的写权限，那属于"清理降级"的合法分支（ADR-0005）。

### 4.2 超分的输入文件（#72，ADR-0008 决定 1）

超分上传的源图落在 ComfyUI 的 input 目录，文件名固定为 `drawrtai_up_<image_id>.png` 且带
`overwrite=true`：

- **每张源图最多一个文件**——不固定文件名 + 不覆盖的话，ComfyUI 会为避让同名文件加 ` (1)` 后缀，
  超分几次就堆几份。固定名 + 覆盖把残留量钉在"被超分过的源图数"这个上界上。
- 后端按 `/upload/image` **响应里**的 `name` 去填 `LoadImage`，而不是拿请求里的名字当事实：
  覆盖是 ComfyUI 的行为，不是我们的假设。
- **v0.3 不自动清理 input 目录**（ADR-0008 决定 1）：跨机部署时后端删不掉它；同机部署也只在
  运维手动清时才会少。这是已知代价，不是 bug。清理方法就是按 glob 删
  `<ComfyUI 的 --input-directory>/drawrtai_up_*.png`；那个目录只在 ComfyUI 那台机器上存在，
  所以不做成配置项（`COMFY_OUTPUT_DIR` 那套自动清理对它不适用）。

## 5. v0.3 端点（§5.1 资产 / §5.2 投稿 / §5.3 作品墙（公开）/ §5.4 审批（管理员）/ §5.5 超分）

本节立"**有哪些端点、谁能用、成功与主要失败状态码**"；行为与字段细节由各功能票补进来：
资产 #71（已补，§5.1）、投稿 #73（已补，§5.2）、审批与最简公开列表 #74（已补，§5.3 / §5.4）、
超分 #72（已补，§5.5）、公开面完整化 #75（详情 / 复用 / 下架 / 页面分页）。
后续实现落地时把细节补进对应小节，**路径与权限不许变**（变了就是契约变更，要走 PR）。

角色：`游客` = 不登录；`本人` = 登录且是资源属主；`管理员` = `role='admin'`。
所有端点沿用 §1 的错误体；下表"主要错误"只列该端点特有的，`401 E_AUTH_REQUIRED`、
`403 E_ACCOUNT_FROZEN`（冻结账号的写操作）、`400 E_BAD_REQUEST`（入参）按通用口径适用，不重复列出。

两条红线写在这里，免得实现时忘掉：

- **公开面没有下载端点**：作品只有形象副本 `GET /api/works/{id}/image`，没有原件；
- **管理员没有"按用户浏览图片"的端点**：只能看待审投稿的审阅副本（ADR-0007 §5）。

### 5.1 资产（#71）

资产 = 用户标记为「可再次使用」的自产图（GLOSSARY）；v0.3 的消费场景是投稿。**永久保留**：
在资产里的图不受保留期约束（ADR-0006 §5），移出只摘标记、不删图；移出后那张图**立刻**按
`created_at` 重新受保留期约束（可能当场就 410）。同一张图重复加入是幂等的；
每用户资产张数上限走配置 `ASSET_MAX`（默认 200）。

| 方法 | 路径 | 权限 | 成功 | 主要错误 |
|---|---|---|---|---|
| GET | `/api/assets` | 本人（读） | `200` | — |
| PUT | `/api/assets/{image_id}` | 本人（写，幂等，重复加入不新增行） | `200` | `404 E_NOT_FOUND`（不是自己的图 / 不存在 / 命中图没有 id）、`410 E_IMAGE_GONE`（加入前就已过保留期）、`409 E_ASSET_FULL`（达到 `ASSET_MAX`） |
| DELETE | `/api/assets/{image_id}` | 本人（写，只摘标记，不删图） | `204` | `404 E_NOT_FOUND`（不是自己的图 / 从没入过资产） |

`GET /api/assets` 返回**当前在资产里**的图，最新加入在前，不分页（上限由 `ASSET_MAX` 兜底）：

```json
{
  "assets": [
    {
      "id": 302,
      "asset_id": 128,
      "url": "/api/images/302",
      "download_url": "/api/images/302/download",
      "created_at": "2026-12-10T09:05:00",
      "favorited": false,
      "in_asset": true,
      "width": 1024,
      "height": 1024,
      "model_name": "Anima_base-v1.0",
      "added_at": "2026-12-11T02:00:00"
    }
  ]
}
```

- **卡片上同时有两套编号，不能混用**（#96）：`id` 是图片 id（`image` 表主键），取图 / 下载 /
  收藏 / 删除 / **移出资产**都用它；`asset_id` 是 asset 行主键（`asset` 表主键），**只有投稿**用它
  （§5.2 请求体的 `asset_id`）。两者在真库里**不相等**——把卡片 `id` 当 `asset_id` 投稿会得到
  `404 E_NOT_FOUND`（不是 500，也不会投成另一张图）。
- 其余卡片字段与 §3.6.3 同源（`url` / `download_url` 由图片 id 拼，不另拼一套），
  `in_asset` 恒为 `true`；`added_at` 是**本次**加入资产的时间（移出后重新加入会刷新它，
  列表顺序也跟着变）。
- `PUT` 返回 `200 {"asset": <同上>}`；`DELETE` 返回 `204`，无响应体。
- **幂等**：对已在资产里的图再 `PUT` 成功，不新增行、不刷新 `added_at`；对已移出的图再 `DELETE`
  也是 `204`（`asset` 行还在，只是标记已摘）。
- **过期优先**：未收藏、未入资产且已过保留期的图**不能**加入资产 → `410 E_IMAGE_GONE`：
  像素已被清理，让它"永久保留"只会得到一张点不开的卡片（与收藏 §3.6.4 的口径一致）。
  已在资产里的图不会被保留期判过期，所以这个 410 只出现在"加入之前就已经过期"的情况。
- **配额**：活跃资产张数达到 `ASSET_MAX` 时，新图与"移出后重新加入"都回 `409 E_ASSET_FULL`；
  已在资产里的图重复 `PUT` 不占新名额，不会因为满额而失败。
- **越权**：别人的图与不存在的图同回 `404 E_NOT_FOUND`（同形，防枚举，ADR-0006 §4）；
  命中审核的图没有行、没有 id（§6），服务端同样按"不存在"处理——不是靠前端藏按钮。
- 冻结账号可以 `GET`（读），`PUT` / `DELETE` → `403 E_ACCOUNT_FROZEN`（ADR-0006 §6 只拦写）。
- 删除图片（§3.6.2）会连带摘掉资产标记（外键级联）：`asset` 行不能指向一张不存在的图。
- 日志只记 `user_id` / `image_id` 与结果，不记提示词或图片内容。

### 5.2 投稿（#73）

投稿 = 把**资产里**的一张自产图送进审批队列（ADR-0007）。作者只能看到自己的投稿；
审批（#74）另行处理，本节的 `status` 是审批流写给作者看的结果。

| 方法 | 路径 | 权限 | 成功 | 主要错误 |
|---|---|---|---|---|
| POST | `/api/submissions` | 本人（管理员不得投稿） | `201` | `422 E_BLOCKED_TEXT`（标题 / 描述命中 L1）、`404 E_NOT_FOUND`（资产不是自己的 / 已移出资产）、`410 E_IMAGE_GONE`（加入资产后像素又被清理）、`400 E_BAD_REQUEST`（标题空白或超长 / 被拒后未改文案）、`409 E_SUBMIT_LIMIT`（待审 5 / 已通过 20 / 同一资产已有在审或已上架 / 被拒 3 次锁定 / 同一资产累计投稿次数到顶） |
| GET | `/api/submissions` | 本人 | `200` | — |
| POST | `/api/submissions/{id}/withdraw` | 作者（`pending` 才可撤回，重复撤回幂等） | `200` | `404 E_NOT_FOUND`（不是自己的 / 不存在）、`400 E_BAD_REQUEST`（已通过等不可撤回状态） |

请求体（`extra="forbid"`，不能传 `image_id` 绕过资产入口）：

```json
{
  "asset_id": 128,
  "title": "晚风里的图书馆",
  "description": "一张安静的插画",
  "hide_prompt": false
}
```

- `asset_id` 取自 `GET /api/assets` 卡片的 **`asset_id`**（asset 表主键），**不是**卡片的 `id`
  （图片 id，§5.1）。`submission.asset_id` 的外键指向 `asset.id`，与 `image_id` 是两套编号；
  传图片 id 回 `404 E_NOT_FOUND`（#96）。
- `title` 必填、去空白后 1–40 字；`description` 选填、≤300 字；`hide_prompt=true` 时**正负提示词
  快照写 NULL**（不是"存着不返回"，ADR-0007 §3）。
- 服务端在投稿时把生成元数据（模型 / 正负提示词 / steps / cfg / sampler / scheduler / denoise /
  seed / 宽高 / `source_created_at`）**快照**进投稿行，供审批页与作品详情使用。
- `status` 状态机：`pending → approved | rejected`；作者 `pending → withdrawn`。被拒后重投必须
  改标题或描述（`400 E_BAD_REQUEST`），同一资产累计被拒 3 次后锁定（`409`，
  `detail.reason="locked"`）；`withdrawn` / 下架不算被拒。
- `E_SUBMIT_LIMIT` 的 `detail` 形如 `{"reason": "pending" | "approved" | "duplicate" | "locked" | "attempts", "max": 5}`：
  前端按 `reason` 分支，不解析文案。
- 同一资产**累计投稿次数**（每次投稿都算：撤回、被拒、下架后重投都算）≤ `SUBMIT_ATTEMPT_MAX`
  （默认 10），到顶后 `409`、`detail.reason="attempts"`；这条与「被拒 3 次锁定」并列——前者限次数，
  后者限结果。三条按资产的锁先于按用户的配额判定（`duplicate` → `locked` → `attempts` → `pending` →
  `approved`）。
- **已终结历史有界**（#84）：每用户只留最近 `SUBMIT_HISTORY_MAX`（默认 20）条 `withdrawn`，超出的行在
  下次投稿 / 撤回时物理删除，残留的审阅副本一并删掉；每个资产的**最新一行**永不删（累计次数靠它计数）。
  `rejected` **不清理**：被拒 3 次锁定与「重投必须改文案」都靠这些行记忆，删了规则就清零；它本身也有界
  （每资产最多 3 条就被锁住）。
  所以 `GET` 的条数上界是「pending 5 + approved 20 + 每资产 ≤3 条 rejected + 最近 N 条 withdrawn +
  每资产最新一行」；`offline` 不在此列——它只能由「审批通过 → 下架」产生，作者每攒一条都要先过一次
  人工审批。
- 标题 / 描述走与生成侧同一个 L1 文本闸（ADR-0002）：命中 `422 E_BLOCKED_TEXT`，**不建行、不落副本、
  不计投稿次数**；云端复核不可用时放行，但 `text_degraded=true` 落库并在响应里返回，#74 的审批页必须标出。
- 审阅副本 = 源图**展示图 WEBP 字节直拷**（不缩放、不重编码），先写 `var/works/pending/{submission_id}.webp`；
  拒绝 / 撤回 / 下架时删除，#74 通过时移到作品路径（ADR-0007 §5）。投稿行只记路径，不记字节。
- 管理员不能投稿（`403 E_FORBIDDEN`）：审批作品的人不能同时是作者；冻结账号可以 `GET`，写操作
  `403 E_ACCOUNT_FROZEN`。
- 别人的投稿、不存在的投稿同回 `404 E_NOT_FOUND`（同形，防枚举）。

`GET /api/submissions` 返回最新在前的完整列表（不分页，条数上界见上一条）：

```json
{
  "submissions": [
    {
      "id": 31,
      "asset_id": 128,
      "image_id": 302,
      "url": "/api/images/302",
      "title": "晚风里的图书馆",
      "description": "一张安静的插画",
      "hide_prompt": false,
      "status": "pending",
      "attempt_no": 1,
      "text_degraded": false,
      "work_id": null,
      "created_at": "2026-12-12T10:00:00",
      "reviewed_at": null,
      "reason": null
    }
  ]
}
```

`POST` 与 `POST .../withdraw` 返回 `200/201 {"submission": <同上>}`；错误体沿用 §1
（`detail` 在 `error.detail` 下）。

### 5.3 作品墙（#74 / #75，公开）

| 方法 | 路径 | 权限 | 成功 | 主要错误 |
|---|---|---|---|---|
| GET | `/api/works` | 游客 | `200`（通过时间倒序、每页 20） | — |
| GET | `/api/works/{id}` | 游客 | `200` | `404 E_NOT_FOUND`（不存在 / 未通过 / 已下架；非属主且非管理员不区分） |
| GET | `/api/works/{id}/image` | 游客 | `200`（公开副本 WEBP；**没有下载端点**） | `404 E_NOT_FOUND` |
| POST | `/api/works/{id}/offline` | 作者（立即生效） | `200` | `404 E_NOT_FOUND` |

#74 落地列表与作品自己的图片副本；#75 补齐详情、复用参数、下架与管理员的强制下架。
以下字段与行为以 #74 / #75 为准，后续票只能加字段，不能改语义。

`GET /api/works?page=1`：

```json
{
  "works": [
    {
      "id": 12,
      "title": "晚风里的图书馆",
      "author_nickname": "小明",
      "image_url": "/api/works/12/image",
      "width": 1024,
      "height": 1024,
      "approved_at": "2026-12-14T02:00:00"
    }
  ],
  "total": 1,
  "page": 1,
  "page_size": 20
}
```

- **游客可读**，不要求登录；`page` 从 1 开始，每页固定 20，越界页码返回空 `works`（不是 404）。
- 只列 **已通过且未下架**（`offline_at IS NULL`）的作品，按 `approved_at` 倒序（同刻按 id 倒序）；
  未通过、被拒、待审、已下架的投稿/作品都不会出现。
- `image_url` **只指向作品自己的公开副本**（`var/works/<id>.webp`），不是源图地址；
  公开面**没有下载端点**、没有 `download_url`。
- `author_nickname` 是通过时的昵称快照；作者注销后固定显示「已注销」（不回落旧昵称）。
- 页面分页（#75）由画廊页按 `total` / `page_size` 翻页：越界页给空列表，不报错。

`GET /api/works/{id}`（#75，游客可读）：

```json
{
  "work": {
    "id": 12,
    "title": "晚风里的图书馆",
    "description": "傍晚的阅览室。",
    "author_nickname": "小明",
    "hide_prompt": false,
    "model": "sdxl_base",
    "model_name": "SDXL Base 1.0",
    "positive_prompt": "evening library",
    "negative_prompt": "nsfw",
    "steps": 25,
    "cfg": 6.5,
    "sampler": "dpmpp_2m",
    "scheduler": "karras",
    "denoise": 0.55,
    "seed": 42,
    "width": 1024,
    "height": 1024,
    "source_created_at": "2026-12-13T23:58:00",
    "approved_at": "2026-12-14T02:00:00",
    "offline_at": null,
    "offline_reason": null,
    "offline_by_nickname": null,
    "is_owner": false,
    "image_url": "/api/works/12/image"
  }
}
```

- **详情与取图只对「看得到的人」开放**：不存在、未通过、已下架的作品，对游客与他人一律
  `404 E_NOT_FOUND`，`detail` 里带 `work_id`；游客与别人看到的是同一个 404（不区分「你的」
  与「别人的」）。**例外**是下架后的属主与管理员：他们仍能读到详情（`offline_at` /
  `offline_reason` / `offline_by_nickname` 有值）与作品副本，用来追溯自己下架了什么；
  游客与他人 404。
- 全部字段来自**作品快照**，不回头读 `image`：源图之后被改、被删、过期、作者注销都不影响详情。
- `hide_prompt=true` 的作品，`positive_prompt` / `negative_prompt` 是 `null`（审批通过时就没有入库）；
  详情页显示「作者未公开参数」，其余元数据照常返回。
- `is_owner` 表示**当前登录用户**（游客一律 `false`）是不是作者——前端按它决定是否显示「下架作品」。
- `offline_by_nickname` 是**下架那一刻的昵称快照**（#90）：管理员强制下架写管理员昵称，作者自下架
  写作者昵称；没下架的作品、以及 #90 之前下架的历史数据都是 `null`。它只在下架后的属主与管理员
  视野里出现——公开面本来就取不到已下架的作品。消息会随作者注销级联删除，作品行不会，所以
  「谁下架的」写在作品自己身上（与 #86 的审批人快照同一口径）。
- 公开面没有下载地址：响应里没有 `download_url`，图片只有 `image_url` 这一个副本地址。

`GET /api/works/{id}/image` 返回 `image/webp`，字节与审批时用的审阅副本完全相同（不缩放、
不重编码）；作品不存在、已下架（非属主且非管理员）、副本文件缺失一律 `404 E_NOT_FOUND`。
下架后的属主与管理员仍可取到这张副本（追溯用）。**没有** `/download`。

`POST /api/works/{id}/offline`（#75，作者本人，立即生效）：

- 成功 `200 {"work": <同上>}`，其中 `offline_at` 已有值、`offline_reason` 为 `null`（作者下架不需要理由）、
  `offline_by_nickname` 是作者昵称快照。
- 下架后作品行仍在，但**对非属主与非管理员立刻消失**（列表、详情、取图都按 404 处理）；
  属主与管理员仍可通过详情与副本追溯。作品副本文件保留。
- 同一件作品重复下架、或不是作者本人 → `404 E_NOT_FOUND`；游客 → `401 E_AUTH_REQUIRED`；
  冻结账号 → `403 E_ACCOUNT_FROZEN`（与投稿 / 生成同一套账号判据）。
- 关联的投稿行同时置为 `offline`：作者可以改标题 / 描述后重新投稿（同一张资产不再被
  「已上架」锁住）。审批拒绝理由字段不动，下架理由记在作品行与通知里。
- 作者每下架一次都收到一条 `work_review` 消息：正文含作品标题与时间；管理员强制下架时
  还含理由与管理员昵称（作者自己下架时正文不写「谁」——动作人就是作者本人；下架人快照
  仍记在作品行，见 `offline_by_nickname`）。

### 5.4 审批（#74，管理员）

| 方法 | 路径 | 权限 | 成功 | 主要错误 |
|---|---|---|---|---|
| GET | `/api/admin/submissions` | 管理员（只列 `pending`） | `200` | `403 E_FORBIDDEN` |
| GET | `/api/admin/submissions/{id}` | 管理员（**仅 `pending`**：审阅副本 + 标题描述 + 元数据快照） | `200` | `404 E_NOT_FOUND` |
| GET | `/api/admin/submissions/{id}/image` | 管理员（**仅 `pending`**） | `200` | `404 E_NOT_FOUND` |
| POST | `/api/admin/submissions/{id}/approve` | 管理员（不能审批自己的投稿） | `200` | `404 E_NOT_FOUND`、`403 E_FORBIDDEN`、`400 E_BAD_REQUEST`、`410 E_IMAGE_GONE` |
| POST | `/api/admin/submissions/{id}/reject` | 管理员（理由必填 ≤200） | `200` | `400 E_BAD_REQUEST`、`403 E_FORBIDDEN`、`404 E_NOT_FOUND` |
| POST | `/api/admin/works/{id}/offline` | 管理员（理由必填 ≤200） | `200` | `400 E_BAD_REQUEST`、`404 E_NOT_FOUND` |

`POST /api/admin/works/{id}/offline` 是 #75 补的**强制下架**：理由必填（与拒绝投稿同一口径，
去首尾空白后 1–200 字），下架后作品立刻从公开面消失（属主与管理员仍可追溯）；作者收到一条
`work_review` 消息（正文含理由、审批人昵称与 UTC 时间）；作品行与投稿行同时记为 `offline`
（下架理由只写在作品行与消息里，不覆写投稿的审批拒绝理由 `reason`），作者可以改标题 /
描述后重新投稿。作品行另存一份**下架人昵称快照** `offline_by_nickname`（#90）：作者注销后
通知随账号消失，作品行仍能回答「谁下架的」（与 #86 的 `reviewed_by_nickname` 对称）。
已下架 / 不存在的作品按 `404 E_NOT_FOUND` 处理，同一件作品不重复下架。

- **只有待审队列**：`GET /api/admin/submissions?status=pending` 只接受 `pending`，其余值
  → `400 E_BAD_REQUEST`；按 `created_at` 升序（先到先审），响应
  `{"submissions": [...], "total": N}`。列表项只有队列字段（id / 标题 / 作者昵称 / 提交时间 /
  投稿次数 / `text_degraded` / `image_url`），**不含提示词与元数据快照**——点开才取详情。
- **没有按用户浏览图库的端点**：管理员能看到的图片只有 `pending` 投稿的审阅副本；不存在
  `/api/admin/images`、`/api/admin/users/{id}/images` 之类入口（ADR-0007 §5）。
- `GET /api/admin/submissions/{id}` **只取待审投稿**（已通过 / 被拒 / 撤回 / 下架按不存在处理）：
  返回投稿快照——标题 / 描述 / `hide_prompt` / `text_degraded` /
  作者昵称 / `model` / `model_name` / `prompt` / `negative_prompt` / `steps` / `cfg` / `sampler` /
  `scheduler` / `denoise` / `seed` / 宽高 / `source_created_at` / 审计字段。审计写在投稿行上、
  没有改写入口；后台不提供"已审记录回看"，`image_url` 只在 `pending` 时非空。
- `hide_prompt=true` 的投稿，`prompt` / `negative_prompt` 在库里就是 NULL，审批响应不会补出来。
- **通过**：生成 `work` 行（作者昵称、标题、描述、隐藏标记、元数据全部取自投稿快照）、把审阅副本
  **move** 到 `var/works/<work_id>.webp`（字节不变）、写审计（`reviewed_by` / `reviewed_at`，
  另在作品行留一份**审批人昵称快照** `reviewed_by_nickname`——源图删除或审批人注销后，
  作品仍能回答「谁批的」）、发一条 `work_review` 消息（带 `submission_id` / `work_id`，
  正文含审批人昵称与 UTC 时间）。源图之后被删、过期、作者注销都不影响作品。
  审阅副本已不在 → `410 E_IMAGE_GONE`，投稿保持 `pending`。
- **拒绝**：`reason` 去首尾空白后 1–200 字；写审计与一条 `work_review` 消息（`work_id` 为空，
  正文含审批人昵称、UTC 时间与理由——被拒的投稿没有作品行，这条消息是它唯一的留痕），
  删除审阅副本，不产生作品。
- **状态机**：只有 `pending` 能通过 / 拒绝；审过之后再调用 → `400 E_BAD_REQUEST`，审计字段
  不会被覆盖。管理员不能审批自己的投稿 → `403 E_FORBIDDEN`（管理员账号本身也不能投稿）。
- 非管理员访问以上端点 → `403 E_FORBIDDEN`；游客 → `401 E_AUTH_REQUIRED`；冻结的管理员
  → `403 E_ACCOUNT_FROZEN`。

### 5.5 超分（#72）

| 方法 | 路径 | 权限 | 成功 | 主要错误 |
|---|---|---|---|---|
| POST | `/api/images/{id}/upscale` | 本人 | `202`（返回 `task_id`；已有产物则直接返回那个产物 id，不重复跑） | `400 E_BAD_REQUEST`（这张图本身就是超分产物）、`403 E_ACCOUNT_FROZEN`（冻结账号）、`404 E_NOT_FOUND`（别人的 / 不存在）、`410 E_IMAGE_GONE`（源图过期或原件没了）、`429 E_QUEUE_FULL` |
| GET | `/api/images/{id}/detail` | 本人 | `200`（**新增** `upscalable`、`upscale_image_id` 两个字段） | `404 E_NOT_FOUND` |

`POST /api/images/{id}/upscale`（无请求体）把一张**已落地**的图放大 4 倍。产物是一张**新图**：
新 `image` 行、`kind=upscale`、`parent_image_id` 指向源图（ADR-0008）。它不覆盖源图，也不返回
一张"临时放大图"。

```json
{
  "task_id": "9d1e...",
  "image_id": null,
  "queue_position": 1,
  "estimated_wait_s": 10
}
```

- `task_id` 与 `image_id` **恰好只有一个非空**：前者是排进队列的新任务（用 §3.4 轮询，
  `kind="upscale"`）；后者表示这张源图之前就超分过，直接给出已有产物 id，**不重复跑**
  （同样的输入、同样的模型，白占 10s 队列）。两次请求之间同一张源图的超分任务还在排队 / 在跑时，
  也返回**同一个** `task_id`，不会排第二个任务；落库那一步还有 `parent_image_id` 的唯一索引兜底。
- `queue_position` / `estimated_wait_s` 与 §3.3 同源（新任务才有意义；返回已有产物时都是 0）。
  超分按 `WAIT_PER_UPSCALE_S` 估时（§2.1）。
- 产物**不可再超分**：它自己是 `kind=upscale`，`POST` 到它会得到 `400 E_BAD_REQUEST`
  （"这张图是超分产物，不能再次超分"）；详情里 `upscalable=false`，页面也不给入口。
- 源图过期（未收藏且满保留期 `/ 原件已被清理`）→ `410 E_IMAGE_GONE`；别人 / 不存在的图 →
  `404 E_NOT_FOUND`（同形，防枚举）；队列满 → `429 E_QUEUE_FULL`；冻结账号 → `403 E_ACCOUNT_FROZEN`
  （超分是生成类写操作，ADR-0006 §6）；游客 → `401 E_AUTH_REQUIRED`。
- 队列里的失败一律映射成 `E_COMFY_DOWN`（连不上 / 超时 / 上传接口不可用）；源图在排队期间过期
  的任务失败码是 `E_IMAGE_GONE`（任务的 `error.code`，HTTP 仍是 200 的任务响应）。
- **超分不重新过 L2**：输入是已经过 L2 的源图，RealESRGAN 只放大、不补语义；派生图继承源图的
  审核结论，追溯链是 `image.parent_image_id`（ADR-0008 决定 6 / ADR-0002 2026-12-13 修订）。
  超分工作流里没有 Nudenet 节点，任务在**判定解析之前**就分流，绝不会被"判定缺失 = 拒绝"误杀。
- **展示与下载分开**（AC）：展示图（`GET /api/images/{id}`）是长边 2048 的 WEBP；
  下载（`GET /api/images/{id}/download`）给原件 PNG——源图 1024 时就是 4096 的那张。
  产物的元数据（模型、正负提示词、采样参数、种子、mode）从源图抄一份，尺寸取**真实像素**；
  属主同源图，保留期从产物自己的 `created_at` 起算，所以它可以收藏、进资产、投稿。
- 产物被删除（§3.6.2）后名额自然释放：再请求一次会重新跑，并复用同一个 ComfyUI 输入文件名
  （见 §4.2）。
- 产物**按自己的保留期**过期（未收藏**且未入资产**、满保留期）后，也不再算"已有产物"：详情里的
  `upscale_image_id` 回到 `null`，再请求一次会重新跑，并**原地重写**那一行（唯一索引不允许同一
  源图两行，行 id 不变）；这样"收藏源图、产物过期"不会被一行墓碑卡到墓碑期满。

入口（UI 层，字段同上）：文生图结果区、历史、收藏、资产面板、详情弹层都读 `upscalable` 决定
是否显示「超分 4 倍」；产物、命中图、没有 id 的图都不显示。判据与按钮只有一份实现
（`static/js/upscale.js` 的 `canUpscale` / `upscaleButton`），资产面板经 #71 的 `galleryActions`
复用同一份。

## 6. v0.4 词库（#105）

运行时真源是 MySQL 的 `lexicon_tag` / `lexicon_meta`；`GET` 公开，写接口统一走管理员权限。
词库是只读生成主链路之外的辅助能力（ADR-0009），不新增稳定错误码。

### 6.1 `GET /api/lexicon/tags` — 词库全部启用词条（公开）

游客可读；只返回 `deleted_at IS NULL` 的词条，不分页。`tags` 按 19 个白名单分类的顺序、
类内按 `id` 升序排列。`version` 是当前词库版本；从未写入过时是 `0`。

```json
{
  "version": 1,
  "tags": [
    {
      "id": "synthetic_style",
      "category": "style",
      "en": "synthetic style",
      "zh": "合成风格",
      "aliases_zh": ["合成风"]
    }
  ]
}
```

词条字段只有 `id / category / en / zh / aliases_zh`。`aliases_zh` 是中文检索别名的**只读**
数组（DB 里为 NULL 时返回 `[]`）；v0.4 不通过 API 编辑别名。审计字段留在库里，不进入读响应。

### 6.2 `POST /api/lexicon/tags` — 新增词条（管理员，201）

请求体 `{"category": "style", "en": "synthetic style", "zh": "合成风格"}`；`extra` 字段
（包括 `id` / `aliases_zh`）一律拒绝。成功返回 `{"tag": {...}}`，字段与 §6.1 的 tag 相同。

- `category` 必须是 19 个白名单分类之一；`en` / `zh` 去首尾空白后必须是 1–200 字。
- `en` 大小写不敏感唯一（含已软删的行）；重复回 `400 E_BAD_REQUEST`。
- `en` 或 `zh` 命中 L1 本地规则（内置最小集 + 本机外部词表）→ `400 E_BAD_REQUEST`；
  词库写入不触发云端复核。
- `id` 由服务端从 `en` 生成稳定 slug（小写、非字母数字折叠为 `_`，冲突加 `_2`、`_3`…）；
  客户端不能指定或修改它。编辑 `en` 也不会改已有 `id`。
- 成功写审计（创建人 / 修改人账号 id + 昵称快照）并把 `version` 加一。

### 6.3 `PATCH /api/lexicon/tags/{id}` — 编辑词条（管理员，200）

请求体可含 `category` / `en` / `zh` 的任意非空子集，至少一个字段；不能带 `null`、`id`、
`aliases_zh` 或未知字段。成功返回 `{"tag": {...}}`。空对象 / 空值 / 非法分类 / 重复 / 违禁词
命中回 `400 E_BAD_REQUEST`；不存在或已软删回 `404 E_NOT_FOUND`。`id` 永远不变；成功递增
`version` 并更新 `updated_by*` / `updated_at`。

### 6.4 `DELETE /api/lexicon/tags/{id}` — 软删词条（管理员，204）

无请求体、无响应体。写 `deleted_at` / `deleted_by` / `deleted_by_nickname`（并记
`updated_by*` / `updated_at`），递增 `version`，**不物理删行**。软删后 §6.1 不再返回它；
再 `PATCH` 或 `DELETE` 回 `404 E_NOT_FOUND`；其 `id` 与大小写不敏感 `en` 仍被占用，不再允许
新建同一 `en`（v0.4 不做回收站 / 恢复）。成功和重复删除都不产生业务日志中的词条原文。

### 6.5 权限、版本、审计与种子

- 游客写 → `401 E_AUTH_REQUIRED`；普通用户 → `403 E_FORBIDDEN`；冻结的管理员 →
  `403 E_ACCOUNT_FROZEN`（`AdminDep`，ADR-0006 §6）。
- `version`：管理员每次成功新增 / 编辑 / 软删各加一；`seed` 首次或部分缺失插入成功后加一
  （整批一次），重复导入没有任何插入时不加。写失败不推进版本。`lexicon_meta` 固定单行 `id=1`。
- `lexicon_tag` 行留存 `created_by(_nickname) / created_at`、`updated_by(_nickname) / updated_at`、
  `deleted_at / deleted_by(_nickname)`；三个 `*_by` 是 `app_user.id` 的可空外键
  （`ON DELETE SET NULL`），昵称快照随行保留。种子行的三个 `*_by` 为 NULL，创建 / 修改昵称快照
  记 `seed`。
- 管理员写入日志只记 tag id 与动作（created / updated / deleted）；不记 `en` / `zh` / 别名。
- 种子导入是一次运维命令（migration 后执行一次即可），**应用启动不会自动 seed**：
  `python scripts/lexicon/seed.py`；从 `data/lexicon/tags.json` 只插缺失 `id`，不覆盖已有行
  （含管理员改过或已软删的行），不依赖网络 / GPU / MySQL 测试。

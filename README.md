# DrawrtAI v0.4

本机 ComfyUI 出图 + 云端 LLM 改写/审核 + 一个带队列的 Web 前端。课程期末作业，
四人四 agent 轮班开发；开发约定见 [`AGENTS.md`](AGENTS.md)，术语见 [`GLOSSARY.md`](GLOSSARY.md)。

## v0.4 有什么

- **词库**：独立 `/lexicon.html` 页面，按 19 类浏览、自由组合、随机、中英对照；管理员可新增 / 编辑 / 软删词条。
  已选英文词可一键导入文生图：无负向词进普通模式，有负向词进高级模式。
- **RAG**：词库是唯一语料；普通模式改写前用 embedding API + LangChain + LanceDB 做混合检索，并把 top-k 词条注入上下文。
  改写输出契约与 L1 位置不变，失败退关键词或无 RAG 继续改写；`DRAWRTAI_RAG_ENABLED=false` 可关闭。
- **MCP**：独立的只读 Streamable HTTP 服务（默认 `127.0.0.1:8765/mcp`），提供
  `list_categories` / `search_tags` / `random_tags`；支持 Bearer token 与进程内限流；只读词库与向量索引，
  不读取用户数据、图片、密钥，也不暴露数据库。
  接入见 [`docs/mcp.md`](docs/mcp.md)。
- **数据与运维**：迁移 `005-lexicon.sql` 新建 `lexicon_tag` / `lexicon_meta`；清洗后的种子
  `data/lexicon/tags.json` 保留 19 类共 1862 条，seed 脚本幂等，应用启动不自动 seed。
- **发布前修复**：#121 隔离测试子进程的运行数据目录，孤儿文件改移入 `quarantine/`（不直接删除）；
  #122 修正导航顺序、词库管理员新增入口与登录 / 词库编辑卡片布局。
- **已知缺口（真实艺术家姓名）**：`artist` 类保留 106 个真实艺术家名；v0.4 不改分类口径、不拦截
  （见 [`docs/moderation.md`](docs/moderation.md) §7）；后续若要补拦截另开红线相关票。

## v0.3 有什么

- **资产**：把生成过的图加入 / 移出资产（`ASSET_MAX` 上限 200）；入了资产的图不再受 7 天保留期约束，
  移出后重新受约束。资产是二次创作的入口，v0.5 的图生图与工作流都从它读图。
- **超分**：4× 放大（RealESRGAN），产物是一张**新图**（`kind=upscale`，`parent_image_id` 指回源图），
  同一源图只超分一次（幂等），产物不可再超分；走同一个串行队列与 worker。
- **投稿与人工审批**：用户从资产选图投稿（标题 / 描述 / 是否隐藏提示词），标题描述过 L1 文本闸；
  管理员在后台看待审列表、通过 / 拒绝（理由必填）；同一资产被拒 3 次锁定，撤回也计入重投次数。
- **作品墙（画廊）**：通过审批的作品以**副本**上墙，对游客开放，分页 + 详情 + 复用参数；
  作者可自下架，管理员可强制下架（必填理由）；作者注销后作品保留，作者显示「已注销」。
- **首页壳与导航**：`home.html` 作为入口壳，六项导航（首页 / 文生图 / 画廊 / 词库 / 用户空间 / 后台；
  后台入口只对管理员显示）。
- **全站视觉统一**：`theme.css` 设计令牌 + 组件样式，`docs/frontend-style.md` 记录约定。

审核口径：v0.3 只多了一个例外——RealESRGAN 纯放大不重跑 L2（派生图继承源图结论，见 ADR-0008）。

## v0.2 有什么

- **账号与会话**：注册 / 登录 / 登出 / 改昵称 / 改密码 / 注销；密码 bcrypt，会话 7 天滑动续期。
  游客能打开页面，**做动作才要求登录**。
- **用户空间**：历史（保留 7 天，可下载 / 收藏 / 删除）、收藏（永久保留）、消息（冻结 / 解冻通知）。
- **图片详情**：放大图 + 完整生成元数据（模型、正负提示词、steps、cfg、sampler、scheduler、denoise、seed、尺寸），
  一键「复用参数」回填高级模式。
- **归属与鉴权**：图片按「图片 id + 属主」取，别人的图与不存在的图统一 404；过期图 410；
  被拦下的图没有行、没有 id，因此只会 404。
- **后台**：管理员登录后进 `/admin.html`，看用户列表、按原因冻结 / 解冻；看不到任何用户的图片与提示词。

## 环境要求

- Windows + PowerShell（开发与演示都在 Windows 上；WSL 未验证）
- Python **3.11+**
- ComfyUI 只在宿主机 `phosicX` 上；其它机器**不需要**装 ComfyUI 也能开发与跑测试
- 云端 LLM 的 key（普通模式改写在 #7 才用得上，骨架阶段可以不填）

## 一条命令装依赖

```powershell
git clone <repo>
cd DrawrtAI
.\scripts\bootstrap.ps1
```

脚本做三件事：必要时创建 `.venv`、`pip install -e ".[dev]"`、打印自检结果。
依赖清单在 [`pyproject.toml`](pyproject.toml)（运行依赖 + `dev` extra）。
如果 PowerShell 因为执行策略拒绝运行脚本（提示"未数字签名"），用：

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\bootstrap.ps1
```

首次使用复制环境模板：

```powershell
Copy-Item .env.example .env
```

`.env` 是本机配置，**永不提交**。ComfyUI 地址只来自 `COMFY_BASE_URL`（宿主机写回环，
其它机器写宿主机地址；IP 会变，所以不写进任何代码或文档）。

## 起服务

v0.2 起后端需要数据库（ADR-0006）：先由运维以 root 执行一次 `db/schema.sql`（建库、建应用账号、
九张表），再在 `.env` 填 `DATABASE_URL`（模板与格式见 [`.env.example`](.env.example)）。
已装旧版的库不用重建：按文件名顺序依次执行 `db/migrations/` 下的脚本（都可重复执行，已跑过的会走空操作）。
v0.3 有四个：`001-v0.3-gallery.sql`（三张新表，`image` / `message` 各加两列）、`002-submission-text-degraded.sql`（投稿文本降级标记）、
`003-work-reviewer-snapshot.sql`（审批人昵称快照）、`004-work-offline-actor.sql`（下架人昵称快照）。
v0.4 新增 `005-lexicon.sql`（词库 `lexicon_tag` / `lexicon_meta` 两张表）。
应用账号只有 DML 权限，**应用永不建表**：`DATABASE_URL` 缺失 / 连不上 / 缺表时服务会打印原因并
拒绝启动，不会出现"页面能开、但每个动作都 500"的半可用状态。

本机没有 MySQL 时，可以造一份 SQLite 开发库来点页面（**只给开发用**，真机验收与演示仍走 MySQL）：

```powershell
.\.venv\Scripts\python.exe scripts\init_dev_db.py     # 造 tmp/dev.db 并打印要填的那行
# 然后把打印出的 DATABASE_URL=sqlite+pysqlite:///./tmp/dev.db 写进本机 .env
```

`pytest` 不需要 MySQL，也不需要这一步——测试自己会造临时的 SQLite 文件库。

需要一个管理员账号时（v0.2，#51；没有注册管理员的 HTTP 入口）：

```powershell
.\.venv\Scripts\python.exe scripts\create_admin.py   # 交互输入邮箱与密码（不回显）
```

已有邮箱会被拒绝，不会把普通用户静默提权。管理员在文生图页登录后直接进入 `/admin.html`：
能看用户列表、按原因冻结/解冻；**看不到**用户的图片与提示词。

词库迁移后导入种子（幂等，只插缺失 id，不覆盖管理员改过的行；应用启动不会自动 seed）：

```powershell
.\.venv\Scripts\python.exe scripts\lexicon\seed.py
```

```powershell
.\.venv\Scripts\python.exe -m uvicorn app.main:app --port 8000
```

- 页面：首页 <http://127.0.0.1:8000/>、文生图 <http://127.0.0.1:8000/index.html>
- 健康检查：`GET /api/health`（ComfyUI 不可达时**仍然 200**，只在 `comfy.reachable` 里如实报告）
- 交互式契约：<http://127.0.0.1:8000/docs>，仓库内的可读版本是 [`docs/api.md`](docs/api.md)

MCP 只读服务（v0.4，#109）的入口是 `.\.venv\Scripts\python.exe scripts\mcp_server.py`（默认
`http://127.0.0.1:8765/mcp`）；环境变量、工具 schema 与 client 配置见 [`docs/mcp.md`](docs/mcp.md)。

## 演示前：一条命令

```powershell
.\scripts\demo.ps1              # 起服务 → 预热 → 真机冒烟；成功后保持运行，Ctrl+C 停
.\scripts\demo.ps1 -NoWait      # 三步都跑完就退出（CI / 快速自检）
.\scripts\demo.ps1 -SkipSmoke   # 只想预热时
```

任何一步失败都会停在那一步、打印原因并停掉自己起的后端；不会出现"以为准备好了，上台却冷启动"。
只想要预热可以单跑：

```powershell
.\.venv\Scripts\python.exe scripts\warmup.py   # 默认预热清单里的 default_model；--model 可重复指定
```

宿主机请把 `COMFY_OUTPUT_DIR` 写进 `.env`（指向 ComfyUI 的 `--output-directory`）：
任务结束后后端会删掉本任务在 ComfyUI 侧留下的输出图片与 `/history` 条目（#10，取舍见
[`docs/adr/0005-comfy-artifact-cleanup.md`](docs/adr/0005-comfy-artifact-cleanup.md)）。
不填只清 `/history`，图片会留在 ComfyUI 输出目录。

**超分（#72）会往 ComfyUI 的 input 目录推源图**：文件名固定 `drawrtai_up_<图片id>.png` + 覆盖，
所以每张被超分过的源图最多留一个文件。v0.3 不自动清理它（ADR-0008 决定 1；ADR-0005 的产物清理
只管 output 目录），要清就在 ComfyUI 那台机器上删 `<--input-directory>/drawrtai_up_*.png`。

## 检查与测试

```powershell
.\.venv\Scripts\python.exe -m ruff check .
.\.venv\Scripts\python.exe -m mypy app
.\.venv\Scripts\python.exe -m pytest
```

`pytest` **不依赖真机、也不依赖 MySQL**：数据库用例跑在 `tmp_path` 下的 SQLite 临时文件库
（每个测试一个文件，连接开 `PRAGMA foreign_keys=ON` + WAL）。建库脚本与模型的一致性由
`tests/test_db.py` 调用生成器的 `check()` 守住（CLI 的 `--check` 同源）——改了 `app/db/models.py`
却忘了重新生成 `db/schema.sql`，CI 会直接红。

`pytest` 的 ComfyUI 部分同样只用假服务：`tests/fake_comfy.py` 会在后台线程里起一个真的 HTTP 假服务
（uvicorn），实现 `/prompt`、`/history/{id}`、`/view`、`/system_stats` 与 `/upload/image`（超分推图，
#72），并支持六种剧本：
`success` / `hit` / `hit_partial` / `timeout` / `http_500` / `verdict_missing`。

端到端闭环（提交 → 轮询 → 取图）由 `tests/test_e2e_fake.py` 覆盖，全程只走假服务。
真机冒烟测试打 `@pytest.mark.gpu`（#10），`COMFY_BASE_URL` 不可达时 skip。

页面的渲染与文案逻辑在可导入的模块里（`static/js/results.js` 出图卡片、`static/js/queue.js`
排队文案；`index.html` 只 import 它们）。`tests/test_static_js.py` 会用**本机的 `node`** 配一个假
document 真跑这些模块，断言产出的 `<img src>` 与状态文案——只 grep 源码的用例抓不到
「所有图都被覆盖成占位图」这种回归（#20）。**没装 node 时这些用例会 skip**（条数随页面模块增长，
不在这里写死），此时页面渲染是没有证据保护的；页面接线本身仍由纯 Python 用例覆盖。

假服务也可以单独起，用来把 `scripts/verify` 的 `--base-url` 指过去：

```powershell
.\.venv\Scripts\python.exe -m tests.fake_comfy --port 8188 --scenario success
```

## 目录结构

```
app/
  main.py            FastAPI 入口（应用工厂 create_app）
  api/               thin 路由：health / errors / auth / account / messages / generate / tasks /
                     images / assets / submissions / queue / lexicon（v0.4）
  core/              config（只读环境变量）、errors（十五码单一来源，v0.3）、logging（只记指纹）、
                     clock（可注入时钟，naive UTC）
  models/            pydantic 请求/响应模型
  services/          comfy（HTTP 客户端）、workflow（按角色灌模板）、model_catalogue（模型清单）、
                     prompt（改写模板与强制负向词）、review（L2 判定）、
                     text_gate + llm（L1 文本闸与云端传输）、
                     queue（任务与串行 worker）、images（按 id 落盘/转码/图片行 + 保留期清理）、
                     assets（资产：加入 / 移出 / 配额，v0.3）、
                     submissions（投稿：从资产进待审、配额 / 锁定、撤回，v0.3）、
                     publication（发布审批：待审队列、通过 / 拒绝、作品快照，v0.3）、
                     works（作品墙公开列表与作品自己的副本，v0.3）、
                     accounts（注册/登录/会话，v0.2）、
                     messages（冻结 / 解冻通知与未读，v0.2）、
                     lexicon（词库表 / 版本 / 管理员 CRUD / seed 导入，v0.4）、
                     rag_embedding（embedding 客户端）、rag_adapter（LangChain / LanceDB 适配器）、
                     rag_service（混合检索与索引同步）、rag_factory（装配与降级）、rag_types（领域类型）、
                     mcp_server（MCP 只读工具 / Bearer 鉴权 / 令牌桶 / 独立进程装配，v0.4）、
                     cloud_http（云端 OpenAI 兼容 HTTP 的共享失败归类，v0.4）、
                     artifacts（ComfyUI 侧产物清理）、warmup（演示预热门）、runtime
  db/                引擎 / 会话 / SQLAlchemy 模型（app/db/，v0.2，ADR-0006）
static/              无构建链前端：home.html（首页入口壳，`/`）、index.html（文生图，提交 → 轮询 → 看图）、
                     space.html（用户页，v0.2）、gallery.html（画廊 / 投稿，v0.3）、
                     admin.html（管理页，v0.2）+ theme.css（#70 样式层）
                     + CENSORED 占位图（FastAPI 挂载在 /）
tests/
  fake_comfy.py      假 ComfyUI 服务（六种剧本）
  test_*.py          契约 / 健康 / 假服务 / 工作流 / L1 文本闸 / 端到端
scripts/
  bootstrap.ps1      一条命令装依赖
  whoami.ps1         打印本机身份与 ComfyUI 可达性
  warmup.py          演示前预热：1 步最小图把 checkpoint 载入 ComfyUI
  demo.ps1           起服务 → 预热 → 冒烟，失败即停
  gen_schema.py      从模型生成 db/schema.sql 的建表段（v0.2）
  init_dev_db.py     造一份本地 SQLite 开发库，让没有 MySQL 的机器也能起服务（v0.2）
  reset_dev_data.py  清空开发库的图片 / 消息 / 会话，默认保留账号、默认 dry-run（v0.2）
  create_admin.py    建管理员账号（v0.2）
  lexicon/           词库种子抽取 / 清洗（#104）与幂等导入 seed.py（#105）
  mcp_server.py      MCP 只读服务（Streamable HTTP，独立进程，v0.4）
  mcp_smoke.py       MCP 官方 SDK client 冒烟（v0.4）
  verify/            四个 ComfyUI-Nudenet 验证脚本
assets/              工作流模板、外部词表样例（moderation/blocklist.example.txt）
docs/                api.md / moderation.md / adr/ / agents/ / model.yaml / PRD
db/                  schema.sql（建库建表，人工执行）+ migrations/NNN-*.sql（v0.2，ADR-0006）
```

校验脚本的参数化说明见 [`scripts/verify/README.md`](scripts/verify/README.md)。

## 已知限制（截至 v0.4.0）

- 任务状态在内存，重启丢队列（ADR-0001）；图片与元数据落库（`image` 表）、文件按 id 落在运行数据目录
  `data_dir`（默认仓库 `var/`，已 gitignore；部署可用 `DRAWRTAI_DATA_DIR` 指到仓库外，位置另行决定），
  取图只认属主（`/api/images/{id}`）。保留期与墓碑（ADR-0006 §5）已接上：
  未收藏**且未入资产**的图满一个保留期（默认 7 天）取图 `410`（行留作墓碑，清理线程删文件并清空提示词），
  再过一个同样长的墓碑期（合计默认 14 天）整行硬删后 `404`；
  收藏与入资产都豁免保留期；启动时把 `data_dir` 里不在库的无主文件移到 `quarantine/`（不直接删除，
  #121）。`IMG_TTL_MIN` 已下线。
- 队列语义（#8）已落地：单 worker 串行生成，`queue_position` + `estimated_wait_s` 给"前方 N 个任务
  / 约 M 秒"，排队数达 `QUEUE_MAX` 立刻 `429 E_QUEUE_FULL`。提示词改写由 #7 接上；
  展示图（WEBP）与下载图（PNG 原件）已由 #4 落地。
- 资产（#71）已落地：历史 / 收藏 / 详情里可把自产图「加入资产」，用户空间多了「资产」页签
  （列表 / 移出 / 跳详情）。资产永久保留、不受保留期约束；移出只摘标记、不删图；重复加入幂等；
  每用户上限 `ASSET_MAX`（默认 200），超出 `409 E_ASSET_FULL`。取图与越权口径同图片端点
  （别人的图与不存在的图同回 404），冻结账号可读不可写。
- 投稿（#73）与历史口径（#84）已落地：作者从资产选一张图投稿，标题 / 描述过 L1 后进待审。每用户
  `SUBMIT_PENDING_MAX`（默认 5）条待审、`SUBMIT_APPROVED_MAX`（默认 20）条已通过；同一资产同时只能
  有一条在审 / 已上架，被拒 3 次锁定。撤回也算一次投稿——同一资产累计到 `SUBMIT_ATTEMPT_MAX`
  （默认 10）后锁定。已终结历史只留最近 `SUBMIT_HISTORY_MAX`（默认 20）条 `withdrawn`（超出的行
  物理删除、残留审阅副本一并删掉），`rejected` 不清理（3 次锁定与重投改文案靠这些行记忆）。
  五项都可配，见 [`.env.example`](.env.example)。
- L1 文本闸（#6）已接入：提交时先判本地规则（内置最小集 + `data_dir/moderation/blocklist.txt` 外部词表，
  默认 `var/moderation/blocklist.txt`），
  命中即 `422 E_BLOCKED_TEXT`、**任务根本不建**；云端纯文本复核判定违规同样拒绝。云端复核
  配了却不可用时放行并标 `degraded`，没配 key 不算降级。词表的格式、启动校验与红线见
  [`docs/moderation.md`](docs/moderation.md)，取舍见
  [`docs/adr/0002-moderation-gates.md`](docs/adr/0002-moderation-gates.md) 的 2026-12-07 修订。
- L2 图像闸（#2）已接入：任务完成后读 `/history` 里的 `nudenet_verdict` 判定，命中的图
  **不下载、不落盘**，展示位换成 `/censored.jpg`（任务状态 `blocked`，下载地址为 `null`）；
  拿不到 verdict 则任务失败并返回 `E_REVIEW_DOWN`（fail-closed，ADR-0002）。
- 八个错误码里没有"内部错误"：worker 的意外异常与路由的未捕获异常都记日志并按
  `E_COMFY_DOWN`（生成服务不可用）返回稳定 JSON，不裸抛 500 给前端。取舍与可观测性补偿见
  [`docs/adr/0004-internal-errors-use-comfy-down.md`](docs/adr/0004-internal-errors-use-comfy-down.md)。
- ComfyUI 侧产物（#10）：任务进入终态（通过 / 命中 / 失败都算）后，后端会删掉本任务的输出图片
  （需要 `.env` 的 `COMFY_OUTPUT_DIR`，见上）与 `/history` 条目。清理是 best-effort，失败只记
  `comfy cleanup degraded …` warning，不影响用户取图。为什么不用 ComfyUI 自己的接口见
  [`docs/adr/0005-comfy-artifact-cleanup.md`](docs/adr/0005-comfy-artifact-cleanup.md)。

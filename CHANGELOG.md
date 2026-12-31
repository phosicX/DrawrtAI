# Changelog

本项目的所有重要变更都记在这里。版本号跟 GitHub 上的 tag 走；每一条都对应主分支里已合并的 PR。

## [v0.4.0] — 2026-12-31

词库、RAG 与 MCP：独立词库页 + 普通模式改写前检索注入 + 独立只读 MCP 服务。
ADR：[`docs/adr/0009-lexicon-rag-mcp.md`](docs/adr/0009-lexicon-rag-mcp.md)。
发布前修复：#121 数据目录隔离与孤儿清扫、#122 导航 / 登录 / 词库界面。

### 新增

- **契约与依赖**（#100 / #103）：ADR-0009 与 GLOSSARY 定下词库 / RAG / MCP 边界；依赖 spike
  锁定 Windows + Python 3.13 的 `lancedb`、`langchain-core`、`langchain-lancedb`、`mcp` 版本与 API 用法。
- **词库数据**（#104）：19 类白名单 + 违禁词扫描 + 人工抽查；1960 条参考词条清洗为 1862 条 SFW 种子
  （blocked 31、duplicate 67），产物 `data/lexicon/tags.json` 与只含计数的报告。
- **词库存储与 API**（#105）：迁移 `005-lexicon.sql` 新建 `lexicon_tag` / `lexicon_meta`；
  `GET /api/lexicon/tags` 公开只读，管理员可新增 / 编辑 / 软删；带审计字段、版本递增与幂等 seed 脚本
  `scripts/lexicon/seed.py`。
- **检索层**（#106）：embedding 客户端、LangChain + LanceDB 混合检索与中文别名；索引记录模型 / 维度 /
  词库版本，启动后台重建、管理员增量同步与 `scripts/lexicon/build_index.py`；embedding 不可用退关键词。
- **RAG 注入**（#107）：普通模式改写前检索 top-k 词条并注入上下文；输出 JSON 契约与 L1 位置不变，
  失败降级，`DRAWRTAI_RAG_ENABLED=false` 时行为与 v0.3.1 一致。
- **词库页面**（#108）：独立 `/lexicon.html`，分类 / 自由组合 / 随机 / 中英对照 / 管理员维护；
  已选英文词可导入文生图（有负向词进高级模式）。
- **MCP 只读服务**（#109）：独立 Streamable HTTP 进程（默认 `127.0.0.1:8765/mcp`），提供
  `list_categories` / `search_tags` / `random_tags`；Bearer token、非回环强制 token、令牌桶限流，
  附官方 SDK client 冒烟与 `docs/mcp.md`。

### 变更

- **版本与文档**（#110）：版本 `0.4.0`；新增 v0.4 发布说明与 CHANGELOG，同步 README / AGENTS /
  PRD / API 契约 / v0.4 计划状态。
- **plan 文档归位**（#111）：`docs/v0.3-plan.md` 迁入 `docs/plans/`，同步 11 处引用。

### 修复

- **数据目录隔离**（#121）：测试子进程使用临时运行数据目录，防止启动时孤儿清扫误删真实
  `var/images` / `var/cache` / `var/works`；孤儿文件不再直接删除，统一移入 `quarantine/`。
- **界面修复**（#122）：导航「用户空间」与「词库」顺序修正，词库管理员新增入口移到顶部，
  登录卡片与词库编辑卡片布局调整。

### 已知缺口

- **真实艺术家姓名未被拦截**：`artist` 类保留 106 个真实艺术家名；v0.4 不改分类口径、不拦截，
  作为已知缺口记录（见 `docs/moderation.md` §7）。后续若要补拦截，另开红线相关票。

## [v0.3.1] — 2026-12-17

修 v0.3.0 上线后的三处问题（投稿 404、账号注销入口、静态资源缓存），无新功能。

### 修复

- **投稿 404「不存在或无权查看」**（#96）：`GET /api/assets` 的卡片现在有两个编号——`id` 是图片 id，
  新增的 `asset_id` 是 `asset` 表主键；`POST /api/submissions` 的 `asset_id` 必须用后者（以前前端传的是
  图片 id，两套编号错位就 404）。`gallery.html` 改传 `selectedAsset.asset_id`；`docs/api.md` §5.1/§5.2
  写清两套编号。
- **账号注销入口缺失**（#96）：用户空间账号页新增「注销账号」区（当前密码 + 确认词「删除」+ 二次确认），
  `api.js` 增加 `deleteAccount`、`auth.js` 增加确认词校验；冻结账号也能注销。
- **发版后 HTML 新、JS 旧**（#96）：静态前端统一 `Cache-Control: no-cache`，浏览器不会再复用旧的
  `api.js` / `gallery.html` 缓存（此前会出现新页面引用新导出、旧脚本却没有该导出的加载错误）。

## [v0.3.0] — 2026-12-15

从「有自己的空间」到「公共的画廊」：资产、超分、投稿与人工审批、作品墙、首页壳与全站样式。
ADR：[`docs/adr/0007-gallery-submission-review.md`](docs/adr/0007-gallery-submission-review.md)、
[`docs/adr/0008-upscale.md`](docs/adr/0008-upscale.md)。

### 新增

- **契约与术语**（#68）：ADR-0007（画廊 / 投稿 / 人工发布审批）、ADR-0008（超分）、GLOSSARY 的 v0.3 术语、
  `docs/plans/v0.3-plan.md`。
- **数据与码表地基**（#69）：三张新表 `asset` / `submission` / `work`；`image` 加 `parent_image_id` 与 `kind`；
  `message` 加 `work_review` 类型与 `submission_id` / `work_id` 外键；迁移 `001`；错误码 13 → 15。
- **样式与导航底座**（#70）：`theme.css` 设计令牌与组件样式、四页共用导航、`docs/frontend-style.md`。
- **资产**（#71）：加入 / 移出 / 列表，幂等，配额 `ASSET_MAX`；入资产的图豁免保留期、移出后重新受约束。
- **超分**（#72）：4× 放大，产物是新图（`kind=upscale`、`parent_image_id`），同源幂等、产物不可再超分；
  走同一个串行队列与 worker。
- **投稿**（#73）：从资产选图投稿，标题 / 描述过 L1 文本闸，待审列表、撤回、被拒 3 次锁定。
- **审批与最简公开列表**（#74）：管理员待审队列、通过 / 拒绝（理由必填）、作品快照与公开副本。
- **公开面完整化**（#75）：作品详情弹窗与复用参数、作者自下架与管理员强制下架、分页。
- **首页壳与导航收口**（#76）：`home.html` 入口壳、全局导航。
- **全站美化**（#77）：四个页面的视觉统一与状态反馈（加载 / 空态 / 错误反馈）。

### 变更

- 改表流程：v0.3 起是「新增 `db/migrations/NNN-*.sql` + 重生成 `db/schema.sql` 生成段」，
  迁移由运维以 root 执行（ADR-0006 §1）——本版本共 4 个迁移：`001` 三表、`002` 投稿文本降级标记、
  `003` 作品审批人快照、`004` 作品下架人快照。
- 错误码 13 → 15：新增 `E_ASSET_FULL`、`E_SUBMIT_LIMIT`。
- 配置新增：`ASSET_MAX`（200）、`SUBMIT_PENDING_MAX`（5）、`SUBMIT_APPROVED_MAX`（20）、
  `SUBMIT_ATTEMPT_MAX`（10）、`SUBMIT_HISTORY_MAX`（20）。

### 审核与审计（review follow-up）

- **#84**：投稿列表无界——撤回也计入重投次数，`withdrawn` 历史按 `SUBMIT_HISTORY_MAX` 物理清理。
- **#86**：审批留痕与作品同寿命——`work.reviewed_by_nickname`；`work_review` 消息正文写全「谁、何时、为什么」。
- **#90**：强制下架的「谁」与作品同寿命——`work.offline_by_nickname`（迁移 `004`）。

## [v0.2.0] — 2026-12-11

从「匿名出图」到「有自己的空间」：账号、归属、历史、收藏、消息、管理员。
ADR：[`docs/adr/0006-accounts-and-mysql.md`](docs/adr/0006-accounts-and-mysql.md)（它取代了 ADR-0003 的「无账号、无会话」）。

### 新增

- **数据库基座**（#46）：MySQL 8.4 + SQLAlchemy 模型；建库脚本分手工段 / 生成段，生成器 `--check` 由 CI 守卫；
  启动只校验「连得上 + 四张表在 + 结构与模型一致」，缺表就拒绝启动，应用永不建表。
- **账号与会话**（#47）：注册 / 登录 / 登出 / 改昵称 / 改密码；bcrypt（cost 12）、7 天滑动会话、
  同 IP + 邮箱 5 分钟 10 次失败限流；错误码 8 → 14。
- **图片落库与归属**（#48）：通过 L2 的图落库落盘，取图改为「图片 id + 属主」，非属主与不存在的图统一 404；
  被拦的图没有行、没有 id；旧的「任务号 + 序号」取图路由删除，错误码 14 → 13。
- **保留期、墓碑、删除与注销**（#49）：未收藏的图 7 天保留，过期立刻 410、行留 7 天当墓碑，
  再 7 天后硬删回 404；`DELETE /api/images/{id}` 是唯一删除入口；注销硬删用户、图片、会话、消息与文件。
- **历史与收藏**（#50）：历史按时间倒序 + 加载更多 + 空态；收藏永久保留、取消收藏不重置保留期。
- **管理员与冻结**（#51）：`scripts/create_admin.py` 是唯一提权途径；用户列表、按原因冻结 / 解冻、
  不能冻结自己；冻结用户只读仍可注销；冻结 / 解冻各生成一条消息。
- **图片详情**（#52）：原尺寸展示图 + 元数据 + 复制参数回填高级模式（保留 seed）。
- **消息**（#53）：冻结 / 解冻通知，未读数，打开即已读，不提供删除。

### 开发者体验

- `scripts/init_dev_db.py`（#55）：没有 MySQL 的机器也能造一份本地 SQLite 开发库把页面点起来。
- `scripts/reset_dev_data.py`（#65）：清空开发库的图片 / 消息 / 会话（默认保留账号，默认 dry-run）。
- `scripts/gen_schema.py`（#46）：从模型生成建库 SQL 的生成段。

### 变更

- `IMG_TTL_MIN` 退役：保留期改为固定 7×24 小时，只出现在 ADR 与配置里。
- 错误码冻结为 13 个：v0.1 的八码 − `E_BLOCKED_IMG` + `E_AUTH_REQUIRED` / `E_LOGIN_FAILED` /
  `E_ACCOUNT_FROZEN` / `E_FORBIDDEN` / `E_NOT_FOUND` / `E_EMAIL_TAKEN`。
- `.env` 新增 `DATABASE_URL`；运行库为 MySQL，测试跑 SQLite 文件库（不开 service 容器）。

## [v0.1.0] — 2026-12-09

文生图跑通：普通 / 高级模式、串行队列、L1 + L2 双闸、CENSORED 占位图、ComfyUI 侧产物清理。

### 新增

- **骨架与契约**（#11）：`app/` 分层、假 ComfyUI 服务、`docs/api.md` 契约、CI 四道门。
- **最小出图链路**（#2）：提交 → 轮询 → 取图；模型清单驱动的选择器（#3）。
- **高级模式参数面板**（#5）：模型、正负提示词、种子、步数、CFG、采样器、调度器、降噪、数量。
- **队列语义**（#8）：单 worker 串行，`queue_position` + `estimated_wait_s`，满员 `429 E_QUEUE_FULL`。
- **一次多图**（#9）：`count` 1–4，一次 ComfyUI 调用出完。
- **L1 文本闸**（#6）：本地规则 + 云端纯文本复核，命中即 `422 E_BLOCKED_TEXT`；negative 语义见 #27 修订。
- **L2 图像闸**（#2 / #14 / #15）：读 `nudenet_verdict` 判定，命中**不下载、不落盘**，展示位指向 `/censored.jpg`。
- **展示图与下载图**（#4）：展示用 WEBP、下载用 PNG 原件。
- **提示词改写与强制负向词**（#7）：普通模式白话 → 提示词，服务端追加强制 negative。
- **产物清理、真机冒烟与演示脚本**（#10）：任务终态清 ComfyUI 侧产物，`demo.ps1` 一键起服务 → 预热 → 冒烟。
- **工作流模板结构校验**（#13）：启动时 dry-run build，模板坏了拒绝启动。

### 变更

- **错误码**：内部错误统一兜底 `E_COMFY_DOWN`，不新增 `E_INTERNAL`（#16，ADR-0004）。

审核红线的取舍见 [`docs/adr/0002-moderation-gates.md`](docs/adr/0002-moderation-gates.md)。

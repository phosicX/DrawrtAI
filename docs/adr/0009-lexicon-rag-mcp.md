# 0009 词库、检索增强（RAG）与 MCP：独立于生成主链路的只读能力

- 状态：已接受（2026-12-24）
- 关联：ADR-0001（运行时形态；本 ADR 只新增一个只读辅助进程，不改生成形态）、ADR-0002（审核闸门与日志口径）、
  ADR-0003（部署：单机/局域网、不公网）、ADR-0006（账号、MySQL 与 migration）、
  `GLOSSARY.md` 的词库 / 词条 / 检索 / RAG 注入 / MCP 工具等条目、`docs/plans/v0.4-plan.md`

## 背景

v0.4 的范围是**词库（独立页面）+ RAG（embedding API + LangChain + 向量库，应用进程内）+ MCP
（Streamable HTTP，server + client 冒烟）**；图生图与用户自建工作流推到 v0.5。

现状里没有这些能力：`app/services/prompt.py` 的 `LlmRewriter.rewrite()` 只发模型模板与用户描述，
是**模板改写**不是 RAG；`app/services/llm.py` 的 `ChatClient` 只有 `complete()`，没有 embedding 接口；
仓库没有词库、向量库或 MCP 代码。课程要求里出现了 RAG 与 MCP 两个关键词，但没有指定向量库、框架或验收方式，
所以由本 ADR 定可演示、可验收的边界。

参考文件 `tmp/提示词生成器.html` 的精选标签库有 19 类、1960 条（`en|zh`），但成人向内容混在普通分类里
（没有纯成人分类），且文件带外部网络调用；它只能作数据源，不能照搬。

必须同时满足的既有约束：单机/局域网、不公网（ADR-0003）；一个 FastAPI 进程、一个串行 worker、
一个 ComfyUI（ADR-0001）；MySQL 8.4，应用账号只 DML，改表走人工 migration 并重生成 `db/schema.sql`
（ADR-0006）；错误码冻结 15 个；L1/L2 审核红线不变；日志不记完整提示词与图片（ADR-0002）。
新能力不得拖累现有生成、审核与前端，要可降级、可关闭、可扩展，后续能开新票增量增改。

## 决定

### 1. 范围与总原则

1. v0.4 只做词库 + RAG + MCP；图生图、用户自建工作流不做。
2. 新能力与生成主链路隔离：不改生成主链路契约，不新增稳定错误码（仍是 15 个），不改 L1/L2 的位置与口径；
   词库/MCP 不得绕开审核红线。
3. 新能力的故障（embedding 不可用、向量库损坏、词库运行期读失败、MCP 进程不可用）**不阻塞生成**；
   按降级处理。新增表按 ADR-0006 纳入启动校验：migration 未执行时应用拒绝启动（既有行为）。
4. 可关闭：`DRAWRTAI_RAG_ENABLED` 默认开启，关闭后改写行为与 v0.3.1 完全一致。

### 2. 词库数据

5. 数据源：只收参考文件精选标签库 19 类经白名单分类 + 违禁词扫描后的 SFW 子集；不搬 Danbooru
   17,011 热词、角色库、预设、翻译、图片反推或它的 JS/关键词打分代码。后续扩来源另开票。
6. 分类白名单 = 参考文件的 19 个分类 id 全部保留（`text` 长句、`extra` 补充、`negative` 负向池都保留）；
   由于成人内容混在普通分类、没有纯成人分类，**只能逐条扫描**，不能整类剔除。清洗 = 逐条违禁词扫描 +
   人工抽查；扫描词表只读本机运行时文件 `var/moderation/blocklist.txt`（与审核共用），不在仓库新增词表，
   文档与报告只写类别与计数、不写具体词。清洗报告只含每类保留/剔除计数。
7. 去重与 id：以 `en`（大小写不敏感）为唯一键；跨分类重复只保留一条，`negative` 分类优先，
   其余按 19 类原顺序先到先得；`id` 为 `en` 派生的稳定 slug（小写、非字母数字→`_`，冲突加后缀；
   编辑 `en` 不改 id）。
8. 中文别名：参考文件的 382 条中文同义词按 `en` 匹配并入词条的 `aliases_zh`，只用于检索，
   不作为可选词条、不进 UI 列表；v0.4 不暴露别名编辑；匹配不上的丢弃并计入报告。
9. 真源：MySQL `lexicon_tag` 表是运行时真源；管理员可新增、编辑、软删除；每行留
   `created_by/created_at`、`updated_by/updated_at`、`deleted_at/deleted_by`（`*_by` 存管理员账号 id
   并附昵称快照）；不建独立审计表（沿用现有「库字段 + logger」），日志只记 tag id + 动作，不记词条全文；
   v0.4 不做回收站/恢复界面。
10. 种子与脚本：`data/lexicon/tags.json`（新增顶层 `data/`；带 `schema_version` 与 `source` 元信息）+
    `scripts/lexicon/`（抽取/清洗脚本）；原始参考 HTML 不进仓库，运行时也不写仓库文件。种子由一次性
    幂等脚本导入（只插缺失 id、不覆盖已有行）；应用启动不自动 seed（避免把管理员删掉的词又种回来）；
    DDL 走新 migration，合并当天由 phosicX 以 root 执行，migration 与 seed 台账贴 v0.4 epic 评论。
11. 坏数据语义：种子 JSON 由 CI 测试守（schema、白名单分类、唯一 id、合成词扫描测试；源文件不在仓库，
    CI 不跑抽取）；运行时词库读失败 → RAG 降级、词库页报错或空态；管理员写入违反校验（空值、非法分类、
    重复、违禁词命中）→ 拒绝并返回现有 `E_BAD_REQUEST`。
12. 词库是 v0.4 RAG 的唯一语料；向量索引只从词库派生，不引入第二套语料（用户数据、图片、作品永不进索引）。

### 3. 词库页面与 API

13. 新增独立页面 `static/lexicon.html` + `static/js/lexicon.js`，路由 `/lexicon.html`；
    `nav.js` 的 `SITE_NAV` 增加第 6 项「词库」（所有角色可见，游客只读）；页面测试的精确五项断言改六项。
    页面约束照旧（`site-nav`、禁内联样式等）。
14. 页面数据走 `GET /api/lexicon/tags` 一次返回全部启用词条（约 2k 条，游客可读），前端本地按分类/关键词
    过滤与随机；管理员写接口 `POST/PATCH/DELETE /api/lexicon/tags`（`require_admin`）；不另开公开的
    向量搜索 API（混合检索只在进程内供 RAG 与 MCP 用）。
15. 正/负池：数据层不存极性；`negative` 分类默认负向池，其余 18 类默认正向池；随机生成按默认池取；
    用户可把任意词条选入正向或负向列表（自由组合）。
16. 导入文生图：已选英文词存 `sessionStorage`，跳 `/index.html?mode=normal|advanced`；无负向 → 普通模式
    （正向词拼成描述填入），有负向 → 高级模式（正/负分别填框）；替换目标提示词字段，不动模型/分辨率/
    采样参数；中英对照开关只影响词库页展示。

### 4. 检索与 RAG

17. 检索方式：混合检索（向量召回 + 关键词/中英别名匹配），合并去重后取 top-k（默认 6）；embedding
    不可用时纯关键词兜底；不引入 jieba/BM25 重依赖（除非 spike 证明必要）。
18. 注入：只在普通模式改写前注入；query = 用户自然语言描述（可拼画风 `paint_style`），检索 top-k
    词条作为改写上下文；高级模式不改写、不注入；改写输出的 JSON 契约不变；L1 位置不变。
19. 开关与降级：RAG 默认开启、可配置关闭；embedding/向量检索/LangChain 任一步失败或超时 → 先退关键词
    检索，再不行就无 RAG 继续改写，记 degraded 日志；不新增错误码，不阻塞生成。
20. LangChain 边界：只在检索适配器内部使用——`langchain-core` 的 `Document`/`Retriever`/`Embeddings`
    抽象 + LanceDB 集成包（优先 `langchain-lancedb`，装不上或不兼容就自写 `BaseRetriever`）+ 必要的
    embeddings 适配；不装 `langchain` 元包（避免 langgraph/langsmith 等无关依赖）；LangChain 类型不出现在
    现有服务层接口上。
21. 解耦：生成主链路只依赖一个内部检索接口（如 `search_tags(query, category, limit) -> 领域词条类型`）；
    LangChain/LanceDB/embedding 实现藏在适配器后；embedding 模型、base URL、向量库路径、开关全部走配置；
    换模型、加来源、加 MCP 工具 = 新票 + 重建索引，不改主链路。
22. 配置：默认 embedding 模型 `text-embedding-v4`；新增 `DRAWRTAI_EMBEDDING_MODEL`（默认 text-embedding-v4）、
    `DRAWRTAI_EMBEDDING_KEY`（未设回退 `DRAWRTAI_PROMPT_KEY`）、`DRAWRTAI_EMBEDDING_BASE_URL`
    （未设回退 `DRAWRTAI_LLM_BASE_URL`）、`DRAWRTAI_EMBEDDING_TIMEOUT_S`（默认 10）、
    `DRAWRTAI_RAG_ENABLED`（默认 true）、`DRAWRTAI_LANCEDB_PATH`（默认 `var/lancedb`）；新增 bool 解析器
    （`1/true/yes/on`、`0/false/no/off`，非法值启动报错）。
23. 向量索引：LanceDB 放 `var/lancedb/`（gitignored、派生缓存）；索引元数据记录 embedding 模型名、维度、
    词库版本（DB 维护版本号，管理员每次写入递增）；索引写入只发生在主应用进程与显式脚本，MCP 进程只读
    索引；启动时校验元数据，缺失/不匹配/版本过期 → 后台异步全量重建（不阻塞启动，期间检索退关键词）；
    管理员增删改后 → 后台异步增量 upsert/delete 受影响 id，失败标脏、退关键词；另提供
    `scripts/lexicon/build_index.py` 手动全量重建；每次检索前校验词库版本（MCP 进程发现过期退关键词并记告警）。
24. 日志与评估：RAG 只记命中条数、词条 id、top_k、耗时、是否降级；不记 query 原文、不记词条全文；
    用固定样例集离线对比无 RAG vs 有 RAG 的检索命中与改写结果，结果进测试或文档；不引入 LLM-as-judge
    自动打分。

### 5. MCP

25. 工具集：v0.4 只做只读最小集 `list_categories()`、`search_tags(query, category?, limit?)`、
    `random_tags(category?, count?, polarity?)`；不做 `suggest_prompt`（会调 LLM，引入成本与审核口径，
    另开票）；工具不触碰用户数据、图片、密钥、数据库。
26. 形态与安全：独立进程 `scripts/mcp_server.py` 跑 Streamable HTTP（不挂进 FastAPI，不加路由/lifespan，
    不把 MCP 故障面带进主应用；它只是只读辅助进程，不改 ADR-0001 的生成形态）；默认监听
    `127.0.0.1:8765`（`DRAWRTAI_MCP_HOST`/`DRAWRTAI_MCP_PORT` 可配）；回环监听时 `DRAWRTAI_MCP_TOKEN`
    可选，非回环监听必须设置 token（Bearer）否则拒绝启动；进程内令牌桶限流（默认 60 次/分钟，可配），
    超限返回 MCP 协议错误（不新增应用错误码）；不暴露用户数据/图片/密钥/数据库。
27. 验收与文档：官方 SDK client 对 Streamable HTTP 端点走通 initialize → tools/list → tools/call；
    `tests/test_mcp_smoke.py`（非 GPU、无外网：临时 SQLite + fake embedding/临时向量目录 + 本地起
    MCP server）与 `scripts/mcp_smoke.py`（演示用）；接入说明放 `docs/mcp.md`（启动命令、环境变量、
    client 配置示例、工具 schema），README 加一行入口。

### 6. 收尾与文档

28. 版本 `0.4.0`；版本字面量按既有 8 处逐个改；新增 `docs/plans/v0.4-plan.md`（照 `v0.3-plan` 结构）；
    `docs/v0.3-plan.md` 一并迁入 `docs/plans/` 并更新现有引用（只改路径，不改内容）；更新 CHANGELOG /
    README / AGENTS / `docs/Simple PRD.md` / `docs/api.md`；milestone v0.4 关闭 = 全部子票 Done +
    v0.4.0 tag/Release。
29. 本轮不拍、留给实现票：具体 API 字段与分页、MCP 工具 schema 细节、词库页布局、扫描后的实际条数、
    迁移编号（下一个可用编号）、测试夹具命名、依赖版本（由依赖 spike 决定）。

## 后果

- 新增依赖（`lancedb`、`langchain-core`、`langchain-lancedb`、`mcp` 等）会显著增大 venv；Windows/Python 3.13
  的轮子与兼容性先由依赖 spike 验证，装不上时按未采纳替代调整并记录。
- 新增一个 migration 与一次手工 seed：按 ADR-0006，migration 未执行时应用启动校验会失败；合并当天由
  phosicX 执行并贴台账。
- embedding 是新的外部依赖：每次普通模式改写多一次 query embedding；最坏情况会等一次 embedding 超时
  （默认 10s）后才降级——这是可用性换来的代价，后续可按观测调小超时。
- 索引最终一致：管理员改动在增量同步完成前，RAG 可能用旧索引或退关键词；词库页直读 DB 即时生效。
- 清洗词表不在仓库，CI 无法重跑真实违禁词扫描，只能守结构、白名单分类与合成词测试；真实扫描是合并前的
  一次本地步骤，残余风险由人工抽查兜底。
- MCP 多一个独立只读进程：部署/演示多一条启动命令；主应用不因此多路由或生命周期。
- 计划文档统一到 `docs/plans/`，需要同步 11 处现有引用（`CHANGELOG.md`、`docs/api.md`、
  `docs/adr/0006`、`app/db/*` 注释、`app/core/errors.py`、`app/services/assets.py`、`tests/test_errors.py`、
  `tests/test_migrations.py`）。
- 课程验收口径若后续变化，靠新票增量补，不改本 ADR 的边界。

## 未采纳的替代

- **仓库 JSON 为运行时真源**：管理员写操作要改仓库文件，运行时权限、git 变脏、并发与审计都弱；MySQL 是既有模式。
- **只用关键词/BM25、不做向量检索**：课程硬要求 RAG 且需要 embedding；也不符合用户已定的 embedding API +
  LangChain + LanceDB。
- **把 MCP 挂进 FastAPI 或塞进生成主链路**：给主应用加路由与生命周期、扩大故障面；主应用监听局域网还会暴露 MCP。
- **MCP 用 stdio**：无法作为独立常驻 HTTP 服务演示；用户已定 Streamable HTTP。
- **装 `langchain` 元包**：会带进 langgraph/langsmith 等无关依赖；只用 core + 集成包。
- **MCP 暴露 `suggest_prompt`**：调 LLM 引入成本与审核口径，另开票。
- **搬 Danbooru 17k 热词/角色库/预设/翻译**：范围与风险都不划算。
- **整类剔除含成人内容的分类**：成人内容混在普通分类里，没有纯成人分类，只能逐条扫描。
- **启动时自动 seed**：会把管理员删掉的词又种回来。
- **公开向量搜索 API、管理员回收站、独立审计表**：v0.4 不做，另开票。
- **RAG 失败时拒绝生成**：RAG 是增强不是闸门，不应把改写打成 `E_LLM_TIMEOUT`。

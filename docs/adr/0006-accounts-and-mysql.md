# 0006 账号、会话与 MySQL 持久化

- 状态：已接受（2026-12-10）
- 关联：取代 ADR-0003 的第 2 条；审核红线（`AGENTS.md §6`）不变；`GLOSSARY.md` 账号 / 用户空间章节

## 背景

v0.1 的产品形态是"无账号、无会话、拿到链接就能取图"（ADR-0003）。v0.2 要做用户空间：
历史、收藏、消息、账号管理，外加管理员的冻结 / 恢复。这要求三件 v0.1 没有的东西——身份、
归属、持久化。本 ADR 定下它们的形状，并明确哪些 v0.1 的约定就此作废。

## 决定

### 1. 存储与 schema

- MySQL 8.4（本机 `D:\MySQL`，库 `drawrtai`）。应用账号 `drawrtai_app@localhost` **只授 DML**
  （SELECT / INSERT / UPDATE / DELETE），**没有 DDL 权限**。
- `db/schema.sql` 由**运维（本项目即 phosicX）以 root 执行一次**，幂等可重跑；应用启动只做
  "连得上 + 表在"校验，缺表打印「请先执行 db/schema.sql」并拒绝启动。**应用永不建表 / 改表。**
- 访问层 SQLAlchemy 2.0 ORM（`app/db/`），驱动 PyMySQL + cryptography（MySQL 8.4 默认
  `caching_sha2_password`，PyMySQL 做完整认证需要 cryptography）。
- `scripts/gen_schema.py` 从模型生成 MySQL 方言 DDL，CI 断言"重新生成 == 仓库里的
  `db/schema.sql`"，防止模型与 DDL 漂移。
- 测试跑 **SQLite 内存库**（`create_all`），不依赖 MySQL，CI 因此不需要 service 容器。
  代价：MySQL 专有行为不在 CI 覆盖，靠真机手工验证一次兜底。
- 不做 Alembic。v0.2 是首次建库；一旦有人跑过旧 schema，改表用手写 `db/migrations/NNN-*.sql`，
  不改已执行的历史文件。
- 数据不跨机共享：各人本机库，演示机用 `phosicX`。

### 2. 身份

- 登录标识是邮箱（存小写、去空白）；昵称只用于展示。
- 密码 bcrypt，cost 12（测试注入 cost 4）；长度 8–64 字符（bcrypt 72 字节上限内）。
- 不做邮箱验证（没有邮件服务），不强制密码复杂度。
- 昵称必填；注册时留空则取邮箱 `@` 前部分（截到 50 字符）。注册成功即登录。
- 登录失败统一回 `E_LOGIN_FAILED`，不区分"邮箱不存在"与"密码错"；同 IP + 邮箱 5 分钟 10 次
  失败限流（进程内计数，不落库）。
- 错误码新增 6 个、共 14 个：`E_AUTH_REQUIRED` / `E_LOGIN_FAILED` / `E_ACCOUNT_FROZEN` /
  `E_FORBIDDEN` / `E_NOT_FOUND` / `E_EMAIL_TAKEN`；内部错误仍由 `E_COMFY_DOWN` 兜底
  （ADR-0004 不变）。

### 3. 会话

- 服务端 `user_session` 表：浏览器持 32 字节随机 token（cookie `drawrtai_sid`，HttpOnly、
  SameSite=Lax，内网 HTTP 不开 Secure），库里只存 `sha256(token)`。
- 有效期 7 天、滑动续期；登出删行；改密删该用户其它会话；冻结与注销删该用户全部会话。
- 每个请求查会话 + 用户，因此"冻结"对下一个请求立即生效。
- 不引入 CSRF token：内网 + SameSite=Lax + 写操作全 POST + 无第三方嵌入。风险记录在此；
  上公网前必须重做，而 ADR-0003 已禁止公网暴露。
- 不需要 `SECRET_KEY`：token 随机、服务端查表，不做签名。

### 4. 归属与访问

- 生成、队列、历史、收藏、消息、账号端点一律要求登录；**游客仍能打开页面**（`/`、`/space.html`），
  只有**动作**（生图、收藏、看历史…）才要求登录。公开端点：`/health`、`/api/models`、
  `/censored.jpg`。
- 图片只能属主取回：`GET /api/images/{id}`（WEBP 展示图）与 `/api/images/{id}/download`
  （PNG 原件）。别人的图与不存在的图**统一 404**（防枚举）；自己的图过期 410；被拦截的图 422。
- v0.1 的 `/api/tasks/{task_id}/images/{i}` 与 `.../download` 两条路由**删除**，
  `docs/api.md` §3.5 / §3.6 与 `static/js/results.js` 同改。
- 任务状态仍是内存态（`?task=` 在同一进程内可用）；后端重启后深链 404，页面提示去历史。
  **不加 `task` 表。**

### 5. 图片、保留与删除

- 通过 L2 审核的每张图一行 `image`；文件 `var/images/<id>.png`（原件）与
  `var/cache/<id>.webp`（展示图）。被拦截的图**不落库、不落文件**，与 v0.1 一致。
- 保留期：未收藏的图从 `created_at` 起 **7×24 小时**；判定在读取前惰性执行，另加启动扫一次。
- 收藏 = `image.favorited_at`；收藏的图不受保留期影响。历史里的"删除"是**彻底删除**
  （行 + 两个文件 + 收藏标记一起消失），前端二次确认。
- 启动时清掉 `var/images/**`、`var/cache/**` 里不在 DB 的文件（v0.1 遗留、无属主），日志记数量。
- 注销账户 = 硬删除：用户行、全部图片行与文件、会话、消息（FK `ON DELETE CASCADE` + 应用删文件）。
  要求重输密码并输入「删除」。
- 时间统一 UTC：连接层 `SET time_zone = '+00:00'`，前端按浏览器时区展示。**实测**本机 MySQL 的
  session 时区是 `SYSTEM`（+08:00），连接后不设的话 DB 默认时间会写成 +08:00 本地时间，与 Python
  写入的 UTC 混在同一张表里。T1 的验收必须包含"连上后 `@@session.time_zone` 为 `+00:00`"。

### 6. 冻结

- `status`（active / frozen）+ `frozen_reason`（≤200 字，**必填**）+ `frozen_at`。
- 冻结用户**可以登录**，但只读：能看历史 / 收藏 / 消息 / 本人资料、能下载自己的图、能登出、
  能注销；禁止生图与入队、收藏 / 取消收藏、删除图片、改昵称、**改密码**、admin 接口。
- 冻结与解冻各生成一条消息；解冻保留历史消息。

### 7. 消息

- 只有两类：`frozen` / `unfrozen`，由管理员操作自动生成；不做人工群发。
- 有未读角标；打开消息页即全部标已读；永久保留；不提供单条删除（随注销消失）。

### 8. 图片详情与复用参数

- 元数据落在 `image` 的显式列：模型、正负提示词、steps、cfg、sampler、scheduler、denoise、
  seed、尺寸、mode、task_id。
- 负向提示词只存**用户可见的那份**，不含服务端强制负向词；强制词在生成时再拼，避免从详情泄露。
- 入口：历史、收藏、**任务结果页**。被拦截的图不可开详情。
- 「复用参数」= 关弹窗、切高级模式、回填上述参数（保留原 seed），并提示已回填。
- v0.2 不显示"作者"行（只有自己）；字段先存，v0.3 画廊再展示。

### 9. 前端骨架

- 两个大页面：`index.html`（**主页**：现有的文生图表单与结果区就留在这里；v0.3 的图生图 / 画廊 /
  工作流在同一页加面板，或各自开 html + 同一个 `nav.js`）与 `space.html`（**用户页**：历史 / 收藏 /
  消息 / 账号），管理员另有 `admin.html`。
- 无构建链、无 hash 路由；页内面板切换；刷新回到本页默认面板。
- 共享模块：`api.js`（fetch + 错误码映射 + 401 处理）、`auth.js`（登录 / 注册面板、游客拦截）、
  `nav.js`（顶部导航）、`detail.js`（详情弹窗）。渲染一律 `createElement` / `textContent`，
  遵守现有"HTML 里不写 `img.src`"的测试约束。

### 10. 配置与日志

- `.env` 新增 `DATABASE_URL`；`IMG_TTL_MIN` 退役，改为 `DRAWRTAI_IMAGE_RETENTION_DAYS=7`；
  新增 `DRAWRTAI_BCRYPT_ROUNDS`（默认 12，测试 4）。
- 不记邮箱全文、密码、hash、token、完整提示词；日志只记 `user_id` / `image_id` / 任务号。

## 后果

- v0.1 的"无账号、无会话、拿到链接就能取图"作废（ADR-0003 第 2 条）；部署面（单机 / 内网、
  不公网）仍然有效。
- v0.1 的 API 测试要带会话：`client` fixture 默认登录一个测试用户，另给 `anon_client` 测游客与越权。
- 应用账号无 DDL 权限，任何人都不能"顺手改表"；改表必须走 SQL + 评审。
- 测试用 SQLite、运行用 MySQL，存在方言差；靠 CI 一致性测试 + 真机手工验证兜。
- 前端从单页变成三页 + 共享模块，`tests/test_static_js.py` 要扩模块清单。
- 每个请求都要查会话表，会话表成为热路径；单机自用、量级很小，不做缓存。

## 未采纳的替代

- **SQLite 作为运行库**：并发写与多机演示都不合适，且用户明确 MySQL。
- **JWT / 签名 cookie**：不能即时撤销——冻结 / 注销后 token 仍有效到过期。
- **独立 `favorites` 表、或收藏时复制副本**：一张图一个身份，`favorited_at` 足够，少一张表。
- **保留期按最后访问滑动**：每次浏览都要写库，且"永久"与"7 天"边界变绕。
- **`task` 表落库**：历史已兜底，状态同步点多；接受"重启后深链失效、提示去历史"。
- **Alembic**：v0.2 没有已部署实例，成本大于收益；手写 `db/migrations/` 起步。
- **单页大而全（v0.2 只开一个 html）**：三个页面并行开发时冲突面更小，也更接近"主页 / 用户页"
  的产品划分。

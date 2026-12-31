# DrawrtAI — Agent 开工须知

课程作业（4 人 / 4 agent 轮流开发；期末交付截止于 **2026-12-24**，2026-12-31 发布收尾）。已发布 `v0.1.0`、`v0.2.0`、`v0.3.0`、`v0.3.1`（tag 同名）；
**当前版本 `v0.4.0`**：词库、RAG、MCP、投稿审批、作品墙与全站样式（发布前修复测试数据目录隔离、导航 / 登录 / 词库界面）；
v0.5 待规划（图生图 / 用户自建工作流）。
一句话：本机 ComfyUI 出图 + 云端 LLM 改写与审核 + 一个带队列的 Web 前端。

**每个会话开始前按顺序读**：本文件 → `docs/adr/` 里相关的那几篇 → 当前 ticket（GitHub issue）。
不确定就停下来问人，**不要自己发明接口或目录结构**。

---

## 1. 环境事实（绝对值，不要猜）

| 项 | 值 |
|---|---|
| 唯一有 ComfyUI + 模型的机器 | `phosicX`（地址不写死，一律读 `.env` 的 `COMFY_BASE_URL`） |
| ComfyUI | `0.45.6`，装在 `E:\Comfy-Desktop\ComfyUI-Installs\Stable Diffusion\ComfyUI` |
| ComfyUI 的 Python | `…\ComfyUI\.venv\Scripts\python.exe`（3.13.12 / torch 2.12.1+cu130） |
| 本项目 Python | 仓库根 `.venv`（3.13）—— **不要用 ComfyUI 的 python 跑后端** |
| 模型目录 | `E:\AI-Generation\stable-diffusion-webui-1.10.1\models\Stable-diffusion`（经 `extra_model_paths.yaml` 挂载） |
| 超分模型 | `…\models\RealESRGAN\RealESRGAN_x4plus.pth` |
| ComfyUI 输出目录 | `E:\Comfy-Desktop\ComfyUI-Shared\output`（`--output-directory`）；后端从 `.env` 的 `COMFY_OUTPUT_DIR` 读它来清产物，代码里不写死 |
| ComfyUI 端口 | `8188`（监听全接口，局域网可访问） |
| 后端端口 | `8000`（v0.1 目标） |
| 显存 | 8 GB（RTX 4070 Laptop）；batch=4 SDXL 实测不 OOM |
| `gh` CLI | `C:\Program Files\GitHub CLI\gh.exe` —— **不在 PATH 上，调用必须写全路径** |
| `node`（前端渲染测试） | 本机 `v24.15`。`tests/test_static_js.py` 用它真跑 `static/js/*.js`（results / queue，模块数会增长）；**要求 ≥ 22.7**——该文件靠语法自动检测当 ESM，更低版本会报错而不是 skip |

实测性能（不要按网上教程估）：SDXL 1024 / 25 步 **15s/张**；`batch_size=4` **60s/4张**；RealESRGAN 1024→4096 **约 10s**。
冷启动要额外 5–15s 加载 checkpoint。

---

## 2. 启动 ComfyUI

**平时**：开着 Comfy Desktop 就行，它自带服务，局域网可达。

**无头启动**（不需要桌面端；桌面端必须先完全退出）：

```powershell
$env:PYTHONUTF8 = '1'          # 必须有，否则中文 Windows 下日志里的 emoji 会让进程崩掉
$env:PYTHONIOENCODING = 'utf-8'
$wd = 'E:\Comfy-Desktop\ComfyUI-Installs\Stable Diffusion\ComfyUI'
& "$wd\.venv\Scripts\python.exe" main.py `
    --listen 0.0.0.0 --port 8188 --disable-auto-launch `
    --output-directory 'E:\Comfy-Desktop\ComfyUI-Shared\output' `
    --input-directory  'E:\Comfy-Desktop\ComfyUI-Shared\input'
```

启动成功的判据：日志出现 `Starting server`，且 `GET http://127.0.0.1:8188/system_stats` 返回 200。
**不要修改 ComfyUI 安装目录，也不要让它自动更新**（0.45.6 是冻结版本）。

---

## 3. 身份与本机配置

身份 = 你机器上的 `git config user.name`（它同时就是 commit author）。不要用 IP 或 Windows 用户名判断"我是谁"。

每台机器两行 `.env`（已 gitignore，不进仓库）：

```
MEMBER=<你的 git user.name>
COMFY_BASE_URL=http://127.0.0.1:8188        # 宿主机自己
COMFY_BASE_URL=http://phosicX:8188          # 其它机器：优先写主机名
```

宿主机**额外一行**（只有它能清 ComfyUI 的输出文件，见 ADR-0005）：

```
COMFY_OUTPUT_DIR=E:\Comfy-Desktop\ComfyUI-Shared\output
```

不填也能跑：任务结束只清 `/history`，输出图片留在 ComfyUI 输出目录（跨机后端时的默认行为）。

**地址只认 `.env` 里的 `COMFY_BASE_URL`。** 宿主机 IP 会随 Wi-Fi / DHCP 变化，所以：

- 任何代码、文档、工作流、脚本里**都不许写死 IP**；`docs/API.yaml` 用的是 `${COMFY_BASE_URL}` 占位
- 优先用主机名（`http://phosicX:8188`），换网络不用改；但主机名会同时解析出一堆 IPv6 链路本地地址，
  若 `whoami.ps1` 显示 `reachable: no`、而宿主机明明开着 ComfyUI，就换成宿主机当前 IP 再试一次
- 主机名/IP 都从宿主机上跑 `.\scripts\whoami.ps1` 得到：它会打印
  `suggested for others: http://<ip>:8188`，把这一行发给另外三个人更新各自的 `.env`
- IP 变了只改 `.env`，不改代码、不用重开 PR

自检（会探测 ComfyUI 是否真的可达）：

```powershell
.\scripts\whoami.ps1
```

**能力靠探测，不靠声明**：`whoami.ps1` 里 `comfy reachable: no` 时，就别跑真机测试，用 mock 继续。

---

## 4. Git / PR 流程

`main` 永远可运行。任何改动都走「票 → 分支 → PR → 他人合并」，**包括只有一个人做的前置票**。
唯一的例外是**文档类**的两档规则（见 §4.3.3）：叙述档可直接推 `main`，契约档可免交叉审自合并。

**这一节对人和 agent 同样适用**。区别只在能力，不在权利：agent 没有绕过的办法，人能直接推 `main`——
但没有分支保护（私有仓免费版没有），所以"能不能"靠约定，不靠技术。人跳过流程时，流程对下一个人就不成立了。

### 4.1 分支规范

- 一张票一条短分支，命名 **`ticket/<issue号>-<短名>`**；分支生命周期 = 这张票的生命周期，合并后删除
- **ID 一律用 issue 号**：v0.1 曾用 T 号（T1 = `#11`、T2 = `#2`），**v0.2 起彻底不用**；
  照 T 号切分支会切到一张已关闭的旧票上
- **分支由实现者自己切**，不要别人代切（分支 + `git config user.name` 共同构成归属证据）
- 切之前必须 `git pull --ff-only`：`main` 一直在动，切在旧基线上必冲突
- 禁止直接往 `main` 提交；`main` 只接受 `gh pr merge --merge` 的合并提交
- 票没做完就要换人：分支必须 `push`（否则对方什么都看不到），并把现状写进票的评论
- 异常：临时验证可以开 `spike/<slug>`，**永不合并**，结论写进票里

### 4.2 开工七步（每个实现会话照抄）

```powershell
$gh = 'C:\Program Files\GitHub CLI\gh.exe'
$N  = 11                                   # ← 本次的 issue 号

git pull --ff-only
& $gh issue view $N                        # 读票，确认 blocked-by 已全部关闭
& $gh pr list --state open --json number,title,headRefName,files   # 谁在并行、改的是哪些文件
git switch -c "ticket/$N-<slug>" main
# /implement $N                           # 内部会跑 tdd 与一次自审 code-review，然后提交
git fetch origin main
git rebase origin/main                     # push 前必须：基于最新 main，冲突就地解
git push -u origin "ticket/$N-<slug>" --force-with-lease
& $gh pr create --fill                     # 正文里写 Closes #$N
```

`gh pr list` 那一步是给你自己看的：如果发现自己的票和在飞的 PR 有 3 个以上文件重叠，就在票里留一句“等 #xx 合并后再 rebase”，不要硬着头皮改同一片代码。

然后把 PR 链接贴回票里并找一个人认领。**不要自己合并。**

### 4.3 Review 与合并

存在两层 review，别搞混：

| 层 | 谁做 | 何时 | 范围 |
|---|---|---|---|
| 自审 | `/implement` 内部自动跑一次 `/code-review` | 每次 implement 结束、commit 前 | 工作区未提交改动 |
| 交叉审 | **另一个人**（另一台机器） | 分支 push、PR 开出来后、合并前 | `main...HEAD` |

- 交叉审**每张票一次**，与 implement 跑了几次无关；改完只审增量：`git diff <上次审的 sha>..HEAD`
- 结论只允许三种：`✅ Approve` / `🔁 Request changes`（列 1–3 条 blocker，每条写「一句话 + 怎么验」）/ `📝 Approve with follow-ups`（问题另开 issue）
- `🔁` 时作者在**同一分支追加 commit**（禁止 amend 已推送的历史），push 后 PR 自动更新
- **同一 PR 最多两轮**；第三轮还不过说明票切大了，降级为「reviewer 写死必须修的 3 条 → 作者改完直接合」
- **reviewer 绝不 push 到作者的分支**，哪怕只改错字；不代改代码
- 不许为了让 PR 过而放宽测试；要改测试先说明理由
- **合并由 review 的人执行**，且必须用他自己的 `gh` 登录（merge commit 的作者就是合并者）：

```powershell
& $gh pr merge <PR号> --merge --delete-branch
```

- **作者是人也一样：不自合**。这条按"角色"论，不按"账号"论——作者只能往自己的分支追加 commit，
  合并这一步永远落在别人身上，哪怕 PR 只改了一行。文档类的例外只有 §4.3.3 的契约档（作者自审后可自合）。

- **合并前两道门**：① `gh pr view <PR> --json mergeable` 必须是 `MERGEABLE`（是 `CONFLICTING` 就退回作者 rebase，别自己解）；② 在自己机器上 `gh pr checkout <PR>` 跑一遍 `pytest`。两道都过才能 merge
- **CI 是硬门禁**：PR 上 `.github/workflows/pr.yml` 必须全绿（ruff / mypy / pytest 的非 GPU 部分）；红的不许合，也不许“先合了再修”

- PR 挂出后 **4 小时内必须有人认领**（`gh pr edit --add-reviewer <账号>` 或票里回一句），否则关键路径会卡死
- 私有仓库免费版没有分支保护，「必须他人 approve」只能靠约定；每天看一眼 `git log --graph` 兜底

### 4.3.1 轻验（fast-check）：只做三件事

**适用**：补漏票 / 改动 ≤150 行 / 只碰一个领域 / 不改对外契约 / 不碰审核·队列·模板的核心逻辑。

**不做**：`/code-review`、通读 diff、改代码、解冲突。

只做三件事，10 分钟内完成：

```powershell
$gh = 'C:\Program Files\GitHub CLI\gh.exe'

& $gh pr diff <PR> --stat                 # ① 范围：是不是只碰了票里说的文件
& $gh pr checkout <PR>
.\.venv\Scripts\python.exe -m pytest      # ② 换机器能跑（自查替代不了的部分）
& $gh pr diff <PR> | Select-String -Pattern 'DRAWRTAI_.*KEY|sk-|password'   # ③ 红线扫描
```

③ 的三条红线，肉眼过一遍即可：

- `.env` / `.venv/` / `var/` 有没有混进 diff
- 日志里有没有完整提示词或图片内容
- blocked 图是否仍然不可下载、不落盘

**结论写法**：`✅ 轻验通过` 或 `🔁 需改（≤3 条）`，附一行“我实际跑了什么 + pytest 结果”，然后由你 merge。

**升级条件**：超过 150 行、改了对外契约、或扫到红线相关改动 → 立即升级为完整两轴，不要硬套轻验。

### 4.3.2 review 收尾：reviewer 直接三选一，执行完贴评论

review（交叉审或轻验）做完，**不允许只给一段总结就结束**；也不以作者回复“合并/要改”为前提。
固定三步：

1. **先落记录到 GitHub**：`gh pr review <PR> --approve --body "..."` 或 `--request-changes`；
   轻验也用 `gh pr review <PR> --comment --body "✅ 轻验通过 / pytest 全绿"`
2. **reviewer 自己三选一并直接执行**（不再把选择题发给作者/项目负责人）：
   - `✅ 通过并合并` → 门禁先过（CI 绿、`mergeable=MERGEABLE`、本地 pytest），再由你
     `gh pr merge <PR> --merge --delete-branch`
   - `🔁 要改` → blocker 写进 PR + 票，作者追加 commit；reviewer 只复审增量
   - `📝 记 follow-up` → **由 reviewer 自己开票并完成分诊**（§4.6：一张票最多 1 张、开票的人负责分诊），然后按前两项之一处理本 PR
3. **执行完贴评论**：在 PR 上回一条结果评论（合并 sha / blocker 清单 / follow-up 号与分诊结论），
   并把结论同步到票（PR 未自动关票时由 reviewer 关闭）。

**以下写法一律判定为「review 未完成」**（见到就是没做完，打回重发）：

- 「待作者决定是否合并 / 是否开票」「等作者回复」
- 「建议 follow-up」「可以另开票」（没有实际开票并分诊）
- 只给结论、不执行对应动作

**为什么这样做**：reviewer 已经做完独立审查并验过门禁，再让作者确认一次是重复审批，且会卡在等回复上。
决策与执行都在 reviewer，结果写在 PR 里可追溯；`作者不自合` 仍是硬规则——合并人永远是 reviewer。

### 4.3.3 文档类：两档规则（不套用完整交叉审）

文档改动按「是不是契约」分两档，**判定只看改了哪些文件**，不看改动大小（大小另算升级条件）。

| 档 | 文件 | 流程 |
|---|---|---|
| **契约档** | `AGENTS.md`、`docs/adr/*`、`docs/api.md`、`docs/API.yaml`、`GLOSSARY.md` | 照旧：票 → 分支 → PR；**免交叉审**，作者自审后自己 `gh pr merge --merge --delete-branch`；合并后 **24h 内**另一人抽查一次 diff（有问题开 follow-up） |
| **叙述档** | `docs/*.md` 的其余文件、`README.md`、`docs/agents/*`、**根目录元数据**（`LICENSE`、`NOTICE`、`.gitignore`、`.gitattributes`、`.editorconfig`、`CHANGELOG.md`、`CONTRIBUTING.md`） | 直接 push `main`，commit 前缀 `docs(chore):`；push 后 CI 必须绿 |

三条硬边（写在规则里比记在脑子里可靠）：

- **混合改动按更严的一档走**：一次改动同时碰两类文件（例如代码 PR 里掺一行文档），整批按最严的那道
  流程处理——含代码就必须走 PR + 完整交叉审，不得借文档档的便利自合。
- **改 ADR 的「决定 / 后果 / 未采纳的替代」段、或一次超过 150 行 → 升级为完整交叉审**，不吃自合并的便利。
  叙述档里出现"改决定"性质的句子（阈值、接口、错误码、审核口径）同样按契约档处理。
- **直推后 CI 红了 = 事故**：立刻修，不许"下次一起修"；`git log origin/main --oneline -- docs AGENTS.md`
  是周末自查命令。

为什么可以松这一档：文档不进运行路径，CI（`push: main` 也触发）仍然守着代码；真正危险的是**契约被单人悄悄改掉**，
所以契约档保留 PR + 事后抽查，只砍掉「改一句话也要等另一台机器在线」的那段等待。

### 4.4 冲突规矩

并行期三个必冲突的热点，开票时就按域拆开，别堆在一个文件里：

| 热点 | 谁改 |
|---|---|
| `app/models/*.py` | 选择器、高级参数、多图——每人一个文件 |
| `static/js/*.js` | 表单 / 结果 / 队列——每人一个模块 |
| 路由注册 | 每人加一行，自动合并 |

- **push 前必须 `git fetch origin main && git rebase origin/main`**；分支基于陈旧 main 是冲突的唯一来源
- **谁后合并谁解冲突**：`git fetch origin main && git rebase origin/main`，解完**重跑 `pytest`**，在 PR 里注明解了哪些文件
- rebase 只在两个时点做：开 PR 前、`main` 前进导致冲突时；review 期间不要 rebase，否则 reviewer 的增量 diff 会全乱
- reviewer 不代解冲突；解冲突的人必须重跑测试并把结果贴进 PR

### 4.5 commit 与提交纪律

- Conventional Commits：`feat(scope):`、`fix(scope):`、`test(scope):`、`docs:`、`chore:`
- **禁止 squash**（会毁掉细粒度记录），**禁止 amend 已推送的提交**
- 不提交 `.env`、`.venv/`、`.idea/`、`tmp/`、生成图片
- 每人 `gh auth status` 必须是自己的账号——否则所有 merge commit 都会记到同一个人头上

### 4.6 follow-up 预算（防止票池膨胀）

review 一定会发现问题，但**不是每个发现都配得上一张票**。规则：

- **一张票最多产出 1 张 follow-up issue**。超过 1 张 = 这张票切大了；剩下的写进票内的"后续清单"，不开票
- 只有三类值得开票：
  1. **红线相关**（审核、密钥、blocked 图不落盘/不可下载）
  2. **spec 明确要求但漏做**（属于补漏，不是新需求）
  3. **需要单独决策**（例如要不要改错误码契约 → 产出一篇 ADR）
- 纯风格、纯优化、"以后可以做" —— **不记**。真想留，就挂 `v0.3` milestone，不进当前版本视野
- **开票的人负责分诊**：在 PR 合并前把它并入现有票、单开一张、或打 `wontfix`；没分诊完这张票不算 Done
- 每周集中 triage 一次 `needs-triage`，不要每次实时处理
- 日常只看 `gh issue list --milestone v0.2` —— 票池膨胀的焦虑，一半来自"我看见了"

**一张票的 Done 定义**：代码合并进 `main` + follow-up 已分诊 + 票已关闭。三者缺一不算完。

---

## 5. 代码规范

目录结构（由 T1 / #11 建立，v0.2 起继续遵守；新增目录要先写 ADR，不要自己发明）：

```
app/
  main.py          FastAPI 入口
  api/             路由（thin）
  core/            config, errors, logging, clock（可注入时钟）
  services/        accounts / admin / artifacts / assets / cloud_http / comfy / images / lexicon / llm /
                   mcp_server（MCP 只读服务，v0.4）/ messages / model_catalogue / prompt / publication /
                   queue / rag_adapter / rag_embedding / rag_factory / rag_service / rag_types / review / runtime /
                   submissions / text_gate / warmup / works / workflow
  models/          pydantic schema
  db/              引擎 / 会话 / SQLAlchemy 模型（v0.2，ADR-0006）
static/            无构建链前端：home.html（首页入口壳，`/`）+ index.html（文生图）+ space.html（用户页）
                   + gallery.html（画廊 / 投稿）+ admin.html + js/*.js
                   + theme.css（#70 样式层，见 docs/frontend-style.md）
                   （由 FastAPI 挂载在 /）
tests/
scripts/           bootstrap.ps1 / whoami.ps1 / warmup.py / demo.ps1 / verify/ /
                   gen_schema.py / init_dev_db.py / reset_dev_data.py / create_admin.py（v0.2） /
                   lexicon/seed.py（v0.4） / mcp_server.py / mcp_smoke.py（v0.4）
docs/              agents/, adr/, api.md
db/                schema.sql（建库建表，人工执行）+ migrations/NNN-*.sql（ADR-0006）
```

- 检查：`.\.venv\Scripts\python.exe -m ruff check .` 与 `-m mypy app`
- 测试：`.\.venv\Scripts\python.exe -m pytest`；真机测试打 `@pytest.mark.gpu`；前端渲染测试要 `node`（见 §1），没装时这些用例 skip
- 错误必须映射成稳定错误码（`E_BLOCKED_TEXT` / `E_COMFY_DOWN` / `E_LLM_TIMEOUT` / `E_QUEUE_FULL`），不要裸抛 500
- 日志：不记完整提示词、不记图片；只记 `sha256 + 分数 + 命中规则`。
  例外（ADR-0002）：L2 命中的图**从未被取回**，没有 sha256 可记，只记 `task_id + 序号 + max_score + 检出标签`

---

## 6. 审核红线（违反就是事故）

PRD v1.0 写的是"传 LLM 检验图片是否不合规"，但事实是：**平台对所有请求（含图片输入）都做审核**，
强 NSFW 图会被 `400 data_inspection_failed` 拦掉，还会触发风控。所以：

1. **L1 文本闸**：本地规则 + 云端 LLM（纯文本）判定用户输入
2. **L2 图像闸（主闸）**：本地 NSFW 分类器判定生成结果。v0.3 起唯一例外是 RealESRGAN 纯放大：
   派生图继承源图结论、不重跑 L2，靠 `parent_image_id` 追溯（ADR-0008 / ADR-0002 2026-12-13 修订）
3. **L3 灰区复核：不做**（ADR-0002，2026-12-09 定案，v0.2 也不做）。灰区送云端的方案已否决；
   **已判定违规的图一律不外传**这条永远成立

配套：

- 判定违规的图**不落库、不落盘、不返回原图 URL**；展示位只能指向 `static/censored.jpg` 这一张静态占位图
  （对外 URL 是 `/censored.jpg`）。v0.2 起（ADR-0006）取图按**图片 id + 属主**鉴权：
  命中图**没有行、没有 id**，按 id 取图只会 404，`E_BLOCKED_IMG` 已随旧取图路由退役。
- 违规图绝不进日志、绝不贴进 issue / PR
- 生成侧强制 negative（`nsfw, nude, gore, …`）；真人姓名类提示词的拦截是**已知缺口**：
  v0.4 定案（2026-12-30）不改 `artist` 类 106 条的分类口径、不拦截，见 `docs/moderation.md` §7；
  后续若要补拦截，另开红线相关票（不混进 #110）。

---

## 7. 真机测试与队列

- 只有 `COMFY_BASE_URL` 可达时才跑真机测试；否则用 `tests/fake_comfy.py` 的假服务
- 同一时刻**只允许一个 ticket 占用 ComfyUI**；开始前在群里说一句，跑完也说一句
- 演示/联调前先"预热门"：`.\scripts\demo.ps1` 按「起服务 → `warmup.py` 预热 → `pytest -m gpu` 冒烟」
  顺序跑，任一步失败即停并打印原因；成功后后端保持运行，`-NoWait` 则跑完就停
- 单独预热：`.\.venv\Scripts\python.exe scripts\warmup.py`（默认清单里的 `default_model`，可重复 `--model`）

---

## Agent skills

### Issue tracker

Issues live in GitHub Issues on `phosicX/DrawrtAI` (private). `gh` CLI, full path `C:\Program Files\GitHub CLI\gh.exe`. See `docs/agents/issue-tracker.md`.

### Triage labels

Five canonical roles: `needs-triage` / `needs-info` / `ready-for-agent` / `ready-for-human` / `wontfix`. See `docs/agents/triage-labels.md`.

### Domain docs

Single-context: `GLOSSARY.md` at the repo root plus `docs/adr/`. See `docs/agents/domain.md`.

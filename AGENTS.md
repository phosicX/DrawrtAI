# DrawrtAI — Agent 开工须知

课程作业（4 人 / 4 agent 轮流开发），截止 **2026-12-24**，当前目标 **v0.1.0**。
一句话：本机 ComfyUI 出图 + 云端 LLM 改写与审核 + 一个带队列的 Web 前端。

**每个会话开始前按顺序读**：本文件 → `docs/adr/` 里相关的那几篇 → 当前 ticket（GitHub issue）。
不确定就停下来问人，**不要自己发明接口或目录结构**。

---

## 1. 环境事实（绝对值，不要猜）

| 项 | 值 |
|---|---|
| 唯一有 ComfyUI + 模型的机器 | `phosicX`（宿主 `172.16.191.27`） |
| ComfyUI | `0.45.6`，装在 `E:\Comfy-Desktop\ComfyUI-Installs\Stable Diffusion\ComfyUI` |
| ComfyUI 的 Python | `…\ComfyUI\.venv\Scripts\python.exe`（3.13.12 / torch 2.12.1+cu130） |
| 本项目 Python | 仓库根 `.venv`（3.13）—— **不要用 ComfyUI 的 python 跑后端** |
| 模型目录 | `E:\AI-Generation\stable-diffusion-webui-1.10.1\models\Stable-diffusion`（经 `extra_model_paths.yaml` 挂载） |
| 超分模型 | `…\models\RealESRGAN\RealESRGAN_x4plus.pth` |
| ComfyUI 端口 | `8188`（监听全接口，局域网可访问） |
| 后端端口 | `8000`（v0.1 目标） |
| 显存 | 8 GB（RTX 4070 Laptop）；batch=4 SDXL 实测不 OOM |
| `gh` CLI | `C:\Program Files\GitHub CLI\gh.exe` —— **不在 PATH 上，调用必须写全路径** |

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
COMFY_BASE_URL=http://127.0.0.1:8188        # 在 phosicX 上
COMFY_BASE_URL=http://172.16.191.27:8188    # 在其它机器上
```

自检（会探测 ComfyUI 是否真的可达）：

```powershell
.\scripts\whoami.ps1
```

**能力靠探测，不靠声明**：`whoami.ps1` 里 `comfy reachable: no` 时，就别跑真机测试，用 mock 继续。

---

## 4. Git / PR 流程

- `main` 永远可运行；一张 ticket 一条短分支：`ticket/NN-slug`（NN 是 issue 编号）
- 开工前：`git pull --ff-only`
- commit 用 Conventional Commits：`feat(scope):`、`fix(scope):`、`test(scope):`、`docs:`、`chore:`
- 合并用 `--no-ff`；**禁止 squash，禁止 amend 已有提交**
- **合并必须由另一个人做**（可以是另一台机器上的 agent，由该成员的人工指令驱动）
- 不提交 `.env`、`.venv/`、`.idea/`、`tmp/`、生成图片
- `gh` 示例（全路径）：

```powershell
$gh = 'C:\Program Files\GitHub CLI\gh.exe'
& $gh issue list --label ready-for-agent
& $gh issue edit 12 --add-assignee @me
& $gh pr create --fill
& $gh pr merge 12 --merge --delete-branch
```

---

## 5. 代码规范

v0.1 目标结构（由 T01 建立，之后所有 ticket 遵守）：

```
app/
  main.py          FastAPI 入口
  api/             路由（thin）
  core/            config, errors, logging
  services/        comfy.py / prompt.py / review.py / queue.py
  models/          pydantic schema
tests/
scripts/           whoami.ps1 / start-comfy.ps1
docs/              agents/, adr/, api.md
```

- 检查：`.\.venv\Scripts\python.exe -m ruff check .` 与 `-m mypy app`
- 测试：`.\.venv\Scripts\python.exe -m pytest`；真机测试打 `@pytest.mark.gpu`
- 错误必须映射成稳定错误码（`E_BLOCKED_TEXT` / `E_COMFY_DOWN` / `E_LLM_TIMEOUT` / `E_QUEUE_FULL`），不要裸抛 500
- 日志：不记完整提示词、不记图片；只记 `sha256 + 分数 + 命中规则`

---

## 6. 审核红线（违反就是事故）

PRD v1.0 写的是"传 LLM 检验图片是否不合规"，但事实是：**平台对所有请求（含图片输入）都做审核**，
强 NSFW 图会被 `400 data_inspection_failed` 拦掉，还会触发风控。所以：

1. **L1 文本闸**：本地规则 + 云端 LLM（纯文本）判定用户输入
2. **L2 图像闸（主闸）**：本地 NSFW 分类器判定生成结果
3. **L3 灰区复核**（可选）：只有 L2 分数在灰区才送云端；**已判定违规的图一律不外传**

配套：

- 判定违规的图**不落盘、不返回任何 URL**
- 违规图绝不进日志、绝不贴进 issue / PR
- 生成侧强制 negative（`nsfw, nude, gore, …`）+ 拦截真人姓名类提示词

---

## 7. 真机测试与队列

- 只有 `COMFY_BASE_URL` 可达时才跑真机测试；否则用 `tests/fake_comfy.py` 的假服务
- 同一时刻**只允许一个 ticket 占用 ComfyUI**；开始前在群里说一句，跑完也说一句
- 演示/联调前先"预热门"：跑一张图把 checkpoint 载入，避免现场冷启动

---

## Agent skills

### Issue tracker

Issues live in GitHub Issues on `phosicX/DrawrtAI` (private). `gh` CLI, full path `C:\Program Files\GitHub CLI\gh.exe`. See `docs/agents/issue-tracker.md`.

### Triage labels

Five canonical roles: `needs-triage` / `needs-info` / `ready-for-agent` / `ready-for-human` / `wontfix`. See `docs/agents/triage-labels.md`.

### Domain docs

Single-context: `GLOSSARY.md` at the repo root plus `docs/adr/`. See `docs/agents/domain.md`.

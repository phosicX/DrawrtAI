# 0005 ComfyUI 侧产物由后端按本地输出目录清理

- 状态：已接受（2026-12-08）
- 关联：issue #10、#2、#4、ADR-0001、ADR-0003、`docs/api.md §4.1`

## 背景

#10 要求：任务结束后（`completed` / `blocked` / `failed` 三种结局都算），ComfyUI 侧不留残渣；
清理失败只能降级为日志告警，**不阻塞用户取图**。残渣有两种：

1. **输出图片**：`SaveImage` 节点写进 ComfyUI `--output-directory` 的 PNG；
2. **`/history` 条目**：带着提交的完整工作流，里面有提示词明文与审核判定。

先确认了能力边界（ComfyUI 0.45.6，冻结版本）：

- `POST /history {"delete": [...]}` 只删历史记录，**不动磁盘文件**（`execution.py` 的
  `delete_history_item` 只 `history.pop`）；
- `/api/jobs`、`/queue`、`/view` 都没有删除输出文件的接口；
- 因此想靠 ComfyUI 自己清文件，只能改安装目录加节点 —— 违反 `AGENTS.md §2`「不要修改
  ComfyUI 安装目录」。

## 决定

1. **history**：用 ComfyUI 的 `POST /history {"delete": [prompt_id]}` 删除。这条记录带着提示词明文，
   无论文件能不能删都必须删。
2. **输出文件**：由后端按 `COMFY_OUTPUT_DIR`（指向 ComfyUI 的 `--output-directory`）直接删：
   先用 `/history` 给出的 `filename` + `subfolder` 精确删除，再用保存节点的
   `filename_prefix`（`drawrtai_<task_id>`）兜底。拒绝逃出该目录的路径。
3. **时机与失败语义**：清理在任务进入终态**之后**执行；`ComfyArtifacts.cleanup()` **永不向上抛**，
   失败只记 `comfy cleanup degraded task=… files_failed=… history_failed=…` warning。
   用户该拿的图已经在 `var/` 里，清理失败不会把成功交付变成 500/410。
4. **没配 `COMFY_OUTPUT_DIR` 不算失败**：只清 history，`CleanupReport.output_dir_unset=true`。
   这是"后端在别的机器上跑"的默认形态，不是降级。

配套：任务表新增 `prompt_id` 与 `comfy_files`；`ComfyClient.delete_history()`；预热（#10）也走
同一套清理，避免"预热"变成新的残渣来源。

## 后果

- 文件清理依赖 **后端与 ComfyUI 同机、且能读该目录**。ADR-0003 的部署形态（后端与 ComfyUI
  同在 `phosicX`）成立，所以 v0.1 可接受；跨机跑后端时就只清 history，图片留在输出目录。
- 换机器/改 ComfyUI 输出目录时，要同步改 `.env` 的 `COMFY_OUTPUT_DIR`；写错了表现为
  `comfy cleanup` 的 warning，不会让任务失败。
- 清理是**按任务**的，不做整目录清扫：文件名前缀与精确路径都来自本次任务，避免误删别人的产物。
- **超时失败是一个窄窗口**：清理发生在任务进入终态的那一刻，如果 ComfyUI 那时仍在执行、之后才写出
  文件，这批文件不在删除范围内。v0.1 不为此去调 `/interrupt`（会改动 ComfyUI 的执行状态，超出
  本票范围）；超时通常意味着 ComfyUI 已经卡住，实际很少写出文件。真遇到时按日志里的
  `task_id` 定位并手工清理。
- 真机测试只断言 history 被删；输出文件能不能删取决于运行环境对该目录的写权限，那属于
  "清理降级"的合法分支。

## 未采纳的替代

- **只清 history，不删文件**：不满足 #10 的 AC，共享输出目录会无限增长。
- **加一个 ComfyUI 自定义节点来删文件**：要改冻结的 ComfyUI 安装，换机还要重新部署，收益不抵成本。
- **改 ComfyUI 启动参数把输出写到临时目录再靠系统清理**：仍不能保证删掉，且要重启 ComfyUI；
  v0.1 的单机部署用不着。
- **清理与新任务并行/异步**：串行 worker 里清理只花毫秒级 IO；异步会引入"文件还在、任务已结束"的
  观测窗口，没有必要。
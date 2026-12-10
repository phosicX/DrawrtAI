# 0004 内部错误维持八码，统一映射为 E_COMFY_DOWN

- 状态：已接受（2026-12-06）；**v0.2 部分修订**（2026-12-10，ADR-0006）：错误码 8 → 13
  （新增 6 个，退役 `E_BLOCKED_IMG`）；内部错误仍映射 `E_COMFY_DOWN`，映射表其余不变
- 关联：issue #16、#1、#11、PR #12、ADR-0001、ADR-0006、`AGENTS.md §5`

## 背景

issue #1 把对外错误码冻结为八个（`E_BAD_REQUEST`、`E_BLOCKED_TEXT`、`E_BLOCKED_IMG`、
`E_QUEUE_FULL`、`E_COMFY_DOWN`、`E_REVIEW_DOWN`、`E_LLM_TIMEOUT`、`E_IMAGE_GONE`），
其中没有"内部错误"或"配置错误"。

PR #12 引入的两条兜底路径都落 `E_COMFY_DOWN`（503）：

- HTTP catch-all（`app/main.py` 的 `handle_unexpected`）：路由未捕获的异常；
- worker 意外异常（`app/services/queue.py` 的 `_execute`）：任务执行中的非预期异常、
  落盘 `OSError`、运行期工作流模板错误。

这避免了裸 500，但造成语义重载：客户端看到 `E_COMFY_DOWN` 时分不清"ComfyUI 挂了"
还是"后端有 bug"。issue #16 要求二选一：等 #1 契约重开时新增 `E_INTERNAL`，或维持八码
并记录取舍。

## 决定

v0.1 **维持八个错误码**，不新增 `E_INTERNAL` / `E_CONFIG`。内部错误继续映射为
`E_COMFY_DOWN`（503），具体分工如下：

1. HTTP catch-all → `E_COMFY_DOWN` 503，用户文案"服务内部错误，请稍后重试"。
2. worker 意外异常 → 任务 `failed` + `E_COMFY_DOWN`，用户文案"生成失败，请稍后重试"；
   图片落盘 `OSError` → "图片落盘失败"；运行期模板错误 → "工作流模板不可用"。
3. `E_COMFY_DOWN` 原有的"连不上 / 5xx / 等待超时"语义不变。
4. 重新评估的时机是 #1 的错误码契约下次重开（不在 v0.1）：若客户端确实需要区分这两类错误，
   先改 #1 契约与本 ADR，再同步码表、测试与前端。

## 可观测性补偿

客户端不区分，服务端必须能区分，否则这个取舍不可运维：

1. **堆栈只进日志**：两条兜底路径都用 `logger.exception()` 记录完整堆栈与异常类型；
   HTTP 错误体不带 `detail`，任务失败体只有 `code + message`（`ErrorInfo` 不序列化
   `detail`），内部信息不泄露给客户端。日志只记异常类型 / 堆栈 / 请求方法+路径 / `task_id`，
   不记提示词与图片，`AGENTS.md §5` 的内容约束不变。
2. **可按任务关联（worker）**：worker 的日志行带 `task_id`
   （`task failed unexpectedly id=<task_id>`），`GET /api/tasks/<id>` 的失败码与日志能对上；
   路由级兜底没有任务号，靠请求方法+路径定位。
3. **按异常类型分诊**：`detail` 字段保留原有语义（落盘 `OSError` / 模板错误写异常文本，
   意外异常只写异常类名），但它不会进 API 响应；排查时用日志里的 `RuntimeError` /
   `OSError` 等类型区分"ComfyUI 故障"与"代码 bug"。
4. **日志是 v0.1 的唯一观测面**：不引入 metrics / Prometheus（超出 v0.1 范围）。
   同类内部错误反复出现时，以日志计数为依据开票，不靠猜。

## 后果

- 客户端重试语义统一为 503：前端只显示 `message` 并提供重试，不区分"服务不可用"与"内部错误"。
  这是为保住八码契约而接受的 UX 折衷。
- 运维排查依赖日志；日志轮转与保留沿用部署环境默认，v0.1 不做集中式日志。
- 将来加码不是改一个枚举：要重开 #1 契约、改本 ADR、同步 `app/core/errors.py`、`docs/api.md`、
  `tests/test_errors.py`；前端经 `GET /api/errors` 动态拉取，不需要复制码表。
- 与 ADR-0001 一致：单进程、单 worker，内部错误的频率应与 ComfyUI 故障同量级；
  若内部错误成为常态，说明该改的是代码，而不是错误码。

## 未采纳的替代

- **现在就加 `E_INTERNAL`**：语义更准，但 #1 已冻结八码，改契约会波及前端、测试、文档
  与所有调用方；v0.1 的前端对这两类错误都只做"显示 message + 重试"，没有区分收益。
  按 issue #16 的措辞，等 #1 契约重开时再议。
- **加 `E_CONFIG` 专收工作流模板错误**：启动自检（`app/services/runtime.py`）已把模板结构
  错误挡在服务启动阶段，运行期模板被替换属罕见边缘情况；单开一个码只会让码表更长。
- **内部错误直接返回 500**：违反 `AGENTS.md §5`（错误必须映射成稳定错误码，不许裸抛 500），
  也会让前端拿到非契约形状的响应。
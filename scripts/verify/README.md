# scripts/verify

这四个脚本是 ComfyUI-Nudenet 补丁的验证工具。它们的共同点是**都能用 `--base-url`**：

| 脚本 | 运行方式 | `--base-url` 的作用 |
|---|---|---|
| `e2e_nudenet.py` | 任意 python | 唯一的 HTTP 脚本：跑两个工作流，从 `/history` 读回 `nudenet_verdict` |
| `nudenet_verdict_test.py` | ComfyUI 的 python | 取 ComfyUI 最新一张出图当样本，离线验证 verdict 与 CENSORED 替换 |
| `nudenet_debug.py` | ComfyUI 的 python | 同上，诊断 ONNX 原始分数 |
| `nudenet_scale_test.py` | ComfyUI 的 python | 同上，比较 0..1 / 0..255 两种输入 |

地址不写死在脚本里：默认读环境变量 `COMFY_BASE_URL`，也可以用 `--base-url` 显式给。
离线脚本也可以完全不走 HTTP：给 `--sample-image <path>`（可重复）即可。

## 例子

```powershell
# 真机端到端（地址来自 .env）
.\.venv\Scripts\python.exe scripts\verify\e2e_nudenet.py --base-url $env:COMFY_BASE_URL

# 离线验证（ComfyUI 自己的 python 里跑）
& "<ComfyUI>\.venv\Scripts\python.exe" scripts\verify\nudenet_verdict_test.py `
    --base-url http://127.0.0.1:8188 `
    --model "<ComfyUI-Shared>\models\Nudenet\nudenet.onnx"

# 没有 ComfyUI 时：直接指定样本
& "<ComfyUI>\.venv\Scripts\python.exe" scripts\verify\nudenet_debug.py `
    --sample-image "E:\some\sample.png" `
    --model "<ComfyUI-Shared>\models\Nudenet\nudenet.onnx"
```

## 机器相关路径

只在 `_common.py` 里出现，且都能覆盖：

| 变量 / 参数 | 默认 | 用途 |
|---|---|---|
| `--vendor-dir` | `vendor/ComfyUI-Nudenet` | 补丁源码 |
| `--model` / `NUDENET_MODEL` | `<ComfyUI-Shared>\models\Nudenet\nudenet.onnx` | ONNX 权重 |
| `COMFY_SHARED_DIR` | `<ComfyUI-Shared>` | 共享目录根 |
| `--censored-image` | `static/censored.jpg` | CENSORED 占位图（同时是 Web 端命中时展示的静态图） |

三个离线脚本**不通过** `--base-url` 做推理（推理在本机 ONNX 上完成），它只负责取样本；
指向 `tests/fake_comfy.py` 也能跑通 HTTP 路径，但拿到的是 1×1 假图，分数没有意义。
`e2e_nudenet.py` 则可以在假服务上完整跑通（假服务同样返回 `nudenet_verdict`）：

```powershell
# 终端 A
.\.venv\Scripts\python.exe tests\fake_comfy.py --port 8188
# 终端 B
.\.venv\Scripts\python.exe scripts\verify\e2e_nudenet.py --base-url http://127.0.0.1:8188
```
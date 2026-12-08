"""高级模式可选的采样器与调度器（#5）。

这两份列表是**对外契约**：`GET /api/models` 原样返回它们，提交校验也用它，前端不得另抄一份。
清单（`docs/model.yaml`）里的默认值必须是这里的成员——否则启动校验直接失败，
而不是等第一次生成才被 ComfyUI 用 400 拒绝。

取值来自 ComfyUI 0.45.6 的 `KSampler` 节点：采样器是精选的 8 个，调度器是全部 9 个。
"""

from __future__ import annotations

#: 高级模式精选的八个采样器（覆盖 Euler / DPM / DPM++ 家族）。
SAMPLERS: tuple[str, ...] = (
    "euler",
    "euler_ancestral",
    "dpm_2",
    "dpm_2_ancestral",
    "dpmpp_2s_ancestral",
    "dpmpp_2m",
    "dpmpp_2m_sde",
    "dpmpp_3m_sde",
)

#: ComfyUI 0.45.6 的全部九个调度器。
SCHEDULERS: tuple[str, ...] = (
    "normal",
    "karras",
    "exponential",
    "sgm_uniform",
    "simple",
    "ddim_uniform",
    "beta",
    "linear_quadratic",
    "kl_optimal",
)

SAMPLER_SET: frozenset[str] = frozenset(SAMPLERS)
SCHEDULER_SET: frozenset[str] = frozenset(SCHEDULERS)
"""演示前预热（#10）：把一个（或几个）模型的 checkpoint 真正载入 ComfyUI。

为什么要跑一张图：ComfyUI 没有"只加载模型"的接口，checkpoint 是在执行工作流时惰性载入的。
所以预热 = 用 1 步、64×64 的最小图走一遍**真实模板**——载入路径与正式出图完全一致，
冷启动的那 5–15 秒就被挪到了演示之前。

预热也会留下 ComfyUI 侧产物（图片 + history），所以跑完立刻走同一套
`ComfyArtifacts` 清理，不把"预热"变成新的残渣来源。

失败不抛异常：返回一条 `ok=False` 的结果，调用方（`scripts/warmup.py` / 演示脚本）
据此决定是否继续。预热失败本身不污染 ComfyUI 的既有状态。
"""

from __future__ import annotations

import logging
import time
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from app.services.artifacts import ComfyArtifacts
from app.services.comfy import ComfyClient, ComfyFailure, wait_for_result
from app.services.model_catalogue import (
    ModelCatalogue,
    SamplerDefaults,
    UnknownModelError,
)
from app.services.workflow import TEMPLATE_NAMES, WorkflowTemplateError, build_workflow

logger = logging.getLogger("drawrtai")

#: 预热的提示词只求"能跑通"，不追求画面；负向词沿用安全底线，避免极小图恰好触发审核。
_WARMUP_PROMPT = "1girl, solo, simple background, masterpiece"
_WARMUP_NEGATIVE = "nsfw, nude, gore, text, watermark, lowres, bad anatomy"
_WARMUP_SIZE = 64


@dataclass(frozen=True, slots=True)
class WarmupResult:
    """一个模型的预热结果；`detail` 只在失败时有值，且不包含提示词原文。"""

    model: str
    ok: bool
    elapsed_s: float
    detail: str | None = None


def warm_up(
    comfy: ComfyClient,
    catalogue: ModelCatalogue,
    *,
    workflow_dir: Path,
    output_dir: Path | None = None,
    models: Sequence[str] | None = None,
    timeout_s: float = 300.0,
) -> list[WarmupResult]:
    """按顺序预热每个模型；返回与输入同序的结果，不抛生成侧异常。"""

    names = list(models) if models else [catalogue.default.name]
    cleaner = ComfyArtifacts(output_dir, comfy)
    return [
        _warm_one(
            comfy,
            catalogue,
            name=name,
            workflow_dir=workflow_dir,
            cleaner=cleaner,
            timeout_s=timeout_s,
        )
        for name in names
    ]


def _warm_one(
    comfy: ComfyClient,
    catalogue: ModelCatalogue,
    *,
    name: str,
    workflow_dir: Path,
    cleaner: ComfyArtifacts,
    timeout_s: float,
) -> WarmupResult:
    started = time.monotonic()
    prompt_id: str | None = None
    prefix = f"drawrtai_warmup_{uuid.uuid4().hex[:8]}"
    try:
        choice = catalogue.resolve(name)
        workflow = build_workflow(
            workflow_dir / TEMPLATE_NAMES[choice.workflow],
            positive=_WARMUP_PROMPT,
            negative=_WARMUP_NEGATIVE,
            filename_prefix=prefix,
            model=choice.model,
            # 1 步就够：目标是把 checkpoint / CLIP / VAE 载进来，不是出可看的图。
            sampler=SamplerDefaults(
                steps=1,
                cfg=1.0,
                sampler_name=choice.model.defaults.sampler_name,
                scheduler=choice.model.defaults.scheduler,
                denoise=1.0,
            ),
            width=_WARMUP_SIZE,
            height=_WARMUP_SIZE,
            count=1,
            seed=0,
        )
        prompt_id = comfy.submit(workflow, client_id=f"warmup-{name}")
        wait_for_result(comfy, prompt_id, timeout_s=timeout_s)
    except (ComfyFailure, UnknownModelError, WorkflowTemplateError) as exc:
        detail = exc.detail if isinstance(exc, ComfyFailure) else str(exc)
        logger.warning("warmup failed model=%s reason=%s", name, detail)
        return WarmupResult(
            model=name,
            ok=False,
            elapsed_s=round(time.monotonic() - started, 1),
            detail=detail,
        )
    finally:
        # 无论成功失败都把这次试跑留下的东西清掉；清理失败由 ComfyArtifacts 自己降级成警告。
        cleaner.cleanup(prompt_id, prefix=prefix)

    elapsed = round(time.monotonic() - started, 1)
    logger.info("warmup ok model=%s elapsed_s=%.1f", name, elapsed)
    return WarmupResult(model=name, ok=True, elapsed_s=elapsed)
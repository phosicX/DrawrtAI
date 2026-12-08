"""健康检查：服务活着就 200；ComfyUI 可达性与文本闸状态只作为字段，不改变状态码。"""

from __future__ import annotations

from dataclasses import asdict

from fastapi import APIRouter, Request

from app import __version__
from app.api.deps import get_runtime
from app.models.api import ComfyHealth, HealthResponse, ModerationHealth, PromptHealth

router = APIRouter()


@router.get("/health", response_model=HealthResponse, summary="健康检查")
def health(request: Request) -> HealthResponse:
    runtime = get_runtime(request)
    probe = runtime.comfy.probe()
    return HealthResponse(
        status="ok",
        version=__version__,
        comfy=ComfyHealth(
            configured=probe.configured,
            reachable=probe.reachable,
            detail=probe.detail,
        ),
        # 闸门状态与响应模型字段一一对应：直接摊开，免得两边各改一半时漏一个。
        moderation=ModerationHealth(**asdict(runtime.text_gate.describe())),
        # #7：普通模式改写有没有配 key。没配时每次普通模式提交都会 504，得让运维看得见。
        prompt=PromptHealth(
            rewrite_configured=runtime.tasks.rewrite_configured,
            model=runtime.settings.prompt_model,
        ),
    )
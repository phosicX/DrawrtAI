"""健康检查：服务活着就 200；ComfyUI 可达性只作为字段，不改变状态码。"""

from __future__ import annotations

from fastapi import APIRouter, Request

from app import __version__
from app.api.deps import get_runtime
from app.models.api import ComfyHealth, HealthResponse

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
    )
"""取图：展示图（T4 改为 WEBP）与下载图（PNG 原件 + attachment）。

命中审核（`blocked=true`）的图，两个入口都返回 `E_BLOCKED_IMG`：§6 要求违规图
既不给下载、也不把原始像素交出去。展示位由 `serializers.image_info()` 换成
CENSORED 占位图，命中时原图根本没落盘，所以这里只认已放行的文件。
"""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse

from app.api.deps import get_runtime, require_image
from app.core.errors import ApiError, ErrorCode

router = APIRouter()


@router.get("/tasks/{task_id}/images/{index}", summary="取展示图")
def get_display_image(task_id: str, index: int, request: Request) -> FileResponse:
    path = _deliverable(task_id, index, request)
    return FileResponse(path, media_type="image/png")


@router.get("/tasks/{task_id}/images/{index}/download", summary="下载 PNG 原件")
def download_image(task_id: str, index: int, request: Request) -> FileResponse:
    path = _deliverable(task_id, index, request)
    return FileResponse(
        path,
        media_type="image/png",
        filename=f"drawrtai-{task_id}-{index:02d}.png",
    )


def _deliverable(task_id: str, index: int, request: Request) -> Path:
    record = require_image(get_runtime(request), task_id, index)
    if record.blocked:
        raise ApiError(
            ErrorCode.E_BLOCKED_IMG,
            "该图片未通过审核，不可查看或下载",
            detail={"task_id": task_id, "index": index},
        )
    # find_image 只返回已落盘的非 blocked 图：这里断言不变量，顺便给 mypy 收窄类型。
    assert record.path is not None
    return record.path

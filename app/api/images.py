"""取图：展示图（T4 改为 WEBP）与下载图（PNG 原件 + attachment）。"""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse

from app.api.deps import get_runtime
from app.core.errors import ApiError, ErrorCode
from app.services.queue import ImageRecord

router = APIRouter()


@router.get("/tasks/{task_id}/images/{index}", summary="取展示图")
def get_display_image(task_id: str, index: int, request: Request) -> FileResponse:
    record = _require_image(task_id, index, request)
    return FileResponse(record.path, media_type="image/png")


@router.get("/tasks/{task_id}/images/{index}/download", summary="下载 PNG 原件")
def download_image(task_id: str, index: int, request: Request) -> FileResponse:
    record = _require_image(task_id, index, request)
    return FileResponse(
        record.path,
        media_type="image/png",
        filename=f"drawrtai-{task_id}-{index:02d}.png",
    )


def _require_image(task_id: str, index: int, request: Request) -> ImageRecord:
    record = get_runtime(request).tasks.find_image(task_id, index)
    if record is None:
        raise ApiError(
            ErrorCode.E_BAD_REQUEST,
            "任务或图片不存在",
            detail={"task_id": task_id, "index": index},
        )
    return record
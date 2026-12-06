"""取图：展示图（T4 改为 WEBP）与下载图（PNG 原件 + attachment）。"""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse

from app.api.deps import get_runtime
from app.core.errors import ApiError, ErrorCode
from app.services.runtime import Runtime
from app.services.tasks import ImageRecord

router = APIRouter()


@router.get("/tasks/{task_id}/images/{index}", summary="取展示图")
def get_display_image(task_id: str, index: int, request: Request) -> FileResponse:
    record = _image_record(get_runtime(request), task_id, index)
    return FileResponse(record.path, media_type="image/png")


@router.get("/tasks/{task_id}/images/{index}/download", summary="下载 PNG 原件")
def download_image(task_id: str, index: int, request: Request) -> FileResponse:
    record = _image_record(get_runtime(request), task_id, index)
    return FileResponse(
        record.path,
        media_type="image/png",
        filename=f"drawrtai-{task_id}-{index:02d}.png",
    )


def _image_record(runtime: Runtime, task_id: str, index: int) -> ImageRecord:
    task = runtime.tasks.get(task_id)
    if task is None:
        raise ApiError(ErrorCode.E_BAD_REQUEST, "任务不存在", detail={"task_id": task_id})
    record = next((image for image in task.images if image.index == index), None)
    if record is None or not record.path.is_file():
        raise ApiError(
            ErrorCode.E_BAD_REQUEST,
            "图片不存在或尚未生成",
            detail={"task_id": task_id, "index": index},
        )
    return record
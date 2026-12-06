"""把内部 Task 翻译成对外 TaskResponse，保证 URL 只在一处拼。"""

from __future__ import annotations

from app.models.api import ErrorInfo, ImageInfo, TaskResponse
from app.services.queue import Task


def image_info(task_id: str, index: int, *, blocked: bool = False) -> ImageInfo:
    base = f"/api/tasks/{task_id}/images/{index}"
    return ImageInfo(index=index, url=base, download_url=f"{base}/download", blocked=blocked)


def task_response(task: Task, queue_position: int) -> TaskResponse:
    return TaskResponse(
        task_id=task.id,
        status=task.status,
        queue_position=queue_position,
        created_at=task.created_at,
        degraded=task.degraded,
        images=[
            image_info(task.id, image.index, blocked=image.blocked) for image in task.images
        ],
        error=None
        if task.error is None
        else ErrorInfo(code=task.error.code, message=task.error.message),
    )
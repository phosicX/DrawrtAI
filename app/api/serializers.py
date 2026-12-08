"""把内部 Task 翻译成对外 TaskResponse，保证 URL 只在一处拼。"""

from __future__ import annotations

from app.models.api import ErrorInfo, ImageInfo, RewrittenPromptsInfo, TaskResponse
from app.services.prompt import RewrittenPrompts
from app.services.queue import ImageRecord, QueuePosition, Task

# 命中审核的图不返回原图 URL：展示位指向这张静态占位图（#14，GLOSSARY 的 CENSORED 占位图）。
CENSORED_IMAGE_URL = "/censored.jpg"


def rewritten_info(rewritten: RewrittenPrompts | None) -> RewrittenPromptsInfo | None:
    """改写产物 → 对外字段。None 原样透传（高级模式没有改写结果）。"""

    if rewritten is None:
        return None
    return RewrittenPromptsInfo(positive=rewritten.positive, negative=rewritten.negative)


def image_info(task_id: str, image: ImageRecord) -> ImageInfo:
    if image.blocked:
        return ImageInfo(
            index=image.index,
            url=CENSORED_IMAGE_URL,
            download_url=None,
            blocked=True,
        )
    base = f"/api/tasks/{task_id}/images/{image.index}"
    return ImageInfo(
        index=image.index,
        url=base,
        download_url=f"{base}/download",
    )


def task_response(task: Task, queue: QueuePosition) -> TaskResponse:
    return TaskResponse(
        task_id=task.id,
        status=task.status,
        queue_position=queue.position,
        estimated_wait_s=queue.estimated_wait_s,
        created_at=task.created_at,
        degraded=task.degraded,
        # 与提交响应同源（同一个 Task.rewritten）：页面轮询/刷新后也拿得到改写结果（#35）。
        rewritten=rewritten_info(task.rewritten),
        images=[image_info(task.id, image) for image in task.images],
        error=None
        if task.error is None
        else ErrorInfo(code=task.error.code, message=task.error.message),
    )
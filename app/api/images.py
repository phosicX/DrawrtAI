"""取图：展示图（WEBP，首次请求懒转码并缓存）与下载图（PNG 原件 + attachment）。

三种失败要分开报，否则前端分不清"地址错了"和"等太久了"：

- 任务号 / 序号不存在 → `400 E_BAD_REQUEST`（从来没有这张图）；
- 命中审核 → `422 E_BLOCKED_IMG`（§6：违规图既不给下载，也不交出原始像素）；
- 有过但已过期或被清理 → `410 E_IMAGE_GONE`。

命中审核的图原图根本没落盘，展示位由 `serializers.image_info()` 换成 CENSORED 占位图，
所以这里只认已放行的文件。
"""

from __future__ import annotations

import logging
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import Response

from app.api.deps import get_runtime, require_image
from app.core.errors import ApiError, ErrorCode
from app.services.images import ImageGone
from app.services.runtime import Runtime

logger = logging.getLogger("drawrtai")

router = APIRouter()


@router.get("/tasks/{task_id}/images/{index}", summary="取展示图（WEBP）")
def get_display_image(task_id: str, index: int, request: Request) -> Response:
    runtime = get_runtime(request)
    original = _deliverable(runtime, task_id, index)
    try:
        payload = runtime.images.read_display(original)
    except ImageGone as exc:
        raise _image_gone(task_id, index) from exc
    except OSError as exc:
        # 转码失败是本机文件的问题，不是审核结论；记任务号与序号，不记图片内容（§5）。
        # 八码里没有"内部错误"，按 ADR-0004 落 E_COMFY_DOWN；异常类型只进日志，不进响应体。
        logger.exception("display transcode failed task=%s index=%d", task_id, index)
        raise ApiError(ErrorCode.E_COMFY_DOWN, "展示图转码失败") from exc
    return Response(content=payload, media_type="image/webp")


@router.get("/tasks/{task_id}/images/{index}/download", summary="下载 PNG 原件")
def download_image(task_id: str, index: int, request: Request) -> Response:
    runtime = get_runtime(request)
    original = _deliverable(runtime, task_id, index)
    try:
        payload = runtime.images.read_original(original)
    except ImageGone as exc:
        raise _image_gone(task_id, index) from exc
    return Response(
        content=payload,
        media_type="image/png",
        headers={
            "Content-Disposition": f'attachment; filename="drawrtai-{task_id}-{index:02d}.png"'
        },
    )


def _deliverable(runtime: Runtime, task_id: str, index: int) -> Path:
    """取一张已放行的原件路径；不存在或不允许看时直接抛稳定错误码。"""

    record = require_image(runtime, task_id, index)
    if record.blocked:
        raise ApiError(
            ErrorCode.E_BLOCKED_IMG,
            "该图片未通过审核，不可查看或下载",
            detail={"task_id": task_id, "index": index},
        )
    # 记录存在就意味着它有过一张图；blocked 已在上一步拦掉，所以这里必有路径。
    assert record.path is not None
    return record.path


def _image_gone(task_id: str, index: int) -> ApiError:
    return ApiError(ErrorCode.E_IMAGE_GONE, detail={"task_id": task_id, "index": index})
"""按图片 id 取图 / 删图（#48、#49）：展示图（WEBP）与下载图（PNG 原件 + attachment）。

展示图在落库时预热，缓存缺失 / 损坏时按需从原件重建。

取图只认**属主**，几种失败要分开报，否则前端分不清"地址错了"和"文件没了"：

- 没有这一行，或者这一行不是你的 → `404 E_NOT_FOUND`（两种情形同一个回答，防枚举）；
- 行还在但已过保留期（未收藏），或文件没了（被清理 / 手工删除） → `410 E_IMAGE_GONE`；
  清理线程还没硬删之前一直 410，不会忽 410 忽 404；
- 墓碑期满、行被清理线程硬删之后 → `404 E_NOT_FOUND`：这一行真的没了；
- 本机转码失败 → `503 E_COMFY_DOWN`（八码里没有内部错误，ADR-0004；异常类型只进日志）。

`DELETE /api/images/{id}` 是**唯一**的单图删除入口（用户显式销毁 = 立刻删行 + 文件 → 404）；
过期图由清理线程按保留期处理，不经过它（ADR-0006 §5）；注销账号的批量删图走
`POST /api/account/delete`，也不经过这里。

命中审核的图**没有行、没有 id**（AGENTS §6），所以根本走不到这里：任何 id 都只会 404。
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, Request
from fastapi.responses import Response

from app.api.deps import AccountDep, ActiveAccountDep, get_runtime
from app.core.errors import ApiError, ErrorCode
from app.services.images import ImageGone, ImageNotFound

logger = logging.getLogger("drawrtai")

router = APIRouter()


@router.get("/images/{image_id}", summary="取展示图（WEBP，需要登录）")
def get_display_image(image_id: int, request: Request, account: AccountDep) -> Response:
    runtime = get_runtime(request)
    try:
        payload = runtime.image_library.read_display(image_id, account.id)
    except ImageNotFound as exc:
        raise _not_found(image_id) from exc
    except ImageGone as exc:
        raise _image_gone(image_id) from exc
    except OSError as exc:
        # 转码失败是本机文件的问题，不是审核结论；只记图片 id，不记图片内容（§5）。
        logger.exception("display transcode failed image=%d", image_id)
        raise ApiError(ErrorCode.E_COMFY_DOWN, "展示图转码失败") from exc
    return Response(content=payload, media_type="image/webp")


@router.get("/images/{image_id}/download", summary="下载 PNG 原件（需要登录）")
def download_image(image_id: int, request: Request, account: AccountDep) -> Response:
    runtime = get_runtime(request)
    try:
        payload = runtime.image_library.read_original(image_id, account.id)
    except ImageNotFound as exc:
        raise _not_found(image_id) from exc
    except ImageGone as exc:
        raise _image_gone(image_id) from exc
    return Response(
        content=payload,
        media_type="image/png",
        headers={"Content-Disposition": f'attachment; filename="drawrtai-{image_id}.png"'},
    )


@router.delete("/images/{image_id}", status_code=204, summary="删除图片（行 + 文件，需要登录）")
def delete_image(image_id: int, request: Request, account: ActiveAccountDep) -> None:
    """用户明确要求销毁：立刻删行 + 文件，之后按 id 取图只有 404（不打墓碑）。

    这是**唯一**的单图删除入口：过期图由清理线程按保留期处理，不走这里（ADR-0006 §5）。
    """

    runtime = get_runtime(request)
    try:
        runtime.image_library.delete(image_id, account.id)
    except ImageNotFound as exc:
        raise _not_found(image_id) from exc


def _not_found(image_id: int) -> ApiError:
    return ApiError(ErrorCode.E_NOT_FOUND, detail={"image_id": image_id})


def _image_gone(image_id: int) -> ApiError:
    return ApiError(ErrorCode.E_IMAGE_GONE, detail={"image_id": image_id})
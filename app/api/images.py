"""按图片 id 取图 / 删图，以及历史与收藏列表（#48、#49、#50）。

展示图（WEBP）与下载图（PNG 原件 + attachment）都由这里提供。

`GET /api/images` 是用户空间两个页签的唯一数据源：`scope=history` 只列"现在还能看"的图，
`scope=favorites` 列收藏（收藏图不受保留期约束）。`PUT|DELETE /api/images/{id}/favorite` 是
保留期豁免的唯一开关（ADR-0006 §5）。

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

#72 起还提供 `POST /api/images/{id}/upscale`：4 倍超分，产物是一张**新图**（ADR-0008）。
它只是把任务排进既有的队列（提交即返回 `task_id`）；已经超分过就返回已有产物 id，不重复跑。
来源图过期 410、别人 / 不存在 404、产物自己不能再超分 400、冻结账号 403（依赖层）。
"""

from __future__ import annotations

import logging
from typing import Annotated, Literal

from fastapi import APIRouter, Query, Request
from fastapi.responses import Response

from app.api.deps import (
    AccountDep,
    ActiveAccountDep,
    get_runtime,
    image_gone,
    image_not_found,
)
from app.api.serializers import image_card_info, image_detail_info
from app.core.errors import ApiError, ErrorCode
from app.models.api import (
    ImageDetailResponse,
    ImageFavoriteResponse,
    ImageListResponse,
    UpscaleResponse,
)
from app.services.images import ImageGone, ImageNotFound, UpscaleNotAllowed

logger = logging.getLogger("drawrtai")

router = APIRouter()

#: 列表分页的上下限；越界交给 FastAPI 的校验错误 → 400 `E_BAD_REQUEST`（与其它端点一致）。
ListLimit = Annotated[int, Query(ge=1, le=100, description="每页张数（1–100，默认 30）")]
ListCursor = Annotated[
    int | None, Query(ge=1, description="上一页最后一张的 id；不传 = 第一页")
]


@router.get(
    "/images",
    response_model=ImageListResponse,
    summary="我的历史 / 收藏图片（需要登录）",
)
def list_images(
    request: Request,
    account: AccountDep,
    scope: Annotated[
        Literal["history", "favorites"],
        Query(description="history = 保留期内我的图；favorites = 我收藏的图"),
    ] = "history",
    limit: ListLimit = 30,
    before: ListCursor = None,
) -> ImageListResponse:
    """最新在前、游标翻页；游客 401，别人的图不会出现。

    - `history`：未收藏且满保留期的图不列（它取图就是 410），所以列表里每张都点得开；
    - `favorites`：只列收藏中的图；收藏不参与保留期；
    - `next_cursor` 为 `null` 表示没有更多。
    """

    runtime = get_runtime(request)
    page = runtime.image_library.list_images(
        account.id,
        favorites_only=scope == "favorites",
        limit=limit,
        before_id=before,
    )
    return ImageListResponse(
        images=[image_card_info(image) for image in page.images],
        next_cursor=page.next_cursor,
    )


@router.put(
    "/images/{image_id}/favorite",
    response_model=ImageFavoriteResponse,
    summary="收藏图片（需要登录）",
)
def favorite_image(
    image_id: int, request: Request, account: ActiveAccountDep
) -> ImageFavoriteResponse:
    """幂等：重复收藏不刷新收藏时间；冻结账号 403；过期图 410（像素可能已经清掉）。"""

    return _set_favorited(image_id, request, account, favorited=True)


@router.delete(
    "/images/{image_id}/favorite",
    response_model=ImageFavoriteResponse,
    summary="取消收藏（需要登录）",
)
def unfavorite_image(
    image_id: int, request: Request, account: ActiveAccountDep
) -> ImageFavoriteResponse:
    """幂等：没收藏过的图取消也成功；取消不重置 `created_at`，过期图取消后立刻 410。"""

    return _set_favorited(image_id, request, account, favorited=False)


def _set_favorited(
    image_id: int, request: Request, account: AccountDep, *, favorited: bool
) -> ImageFavoriteResponse:
    runtime = get_runtime(request)
    try:
        image = runtime.image_library.set_favorited(
            image_id, account.id, favorited=favorited
        )
    except ImageNotFound as exc:
        raise image_not_found(image_id) from exc
    except ImageGone as exc:
        raise image_gone(image_id) from exc
    return ImageFavoriteResponse(image=image_card_info(image))


@router.get(
    "/images/{image_id}/detail",
    response_model=ImageDetailResponse,
    summary="图片详情与生成参数（需要登录，#52）",
)
def get_image_detail(
    image_id: int, request: Request, account: AccountDep
) -> ImageDetailResponse:
    """详情是读操作（ADR-0006 §8）：游客 401，冻结账号仍可看，别人的图与不存在同样 404。"""

    runtime = get_runtime(request)
    try:
        detail = runtime.image_library.get_detail(image_id, account.id)
    except ImageNotFound as exc:
        raise image_not_found(image_id) from exc
    except ImageGone as exc:
        raise image_gone(image_id) from exc
    return ImageDetailResponse(image=image_detail_info(detail))


@router.post(
    "/images/{image_id}/upscale",
    response_model=UpscaleResponse,
    status_code=202,
    summary="4 倍超分（需要登录，#72）",
)
def upscale_image(
    image_id: int, request: Request, account: ActiveAccountDep
) -> UpscaleResponse:
    """把这张图放大 4 倍，产物是一张新图（ADR-0008）。

    - 202 + `task_id`：已经排进队列，用 `/api/tasks/{id}` 轮询；
    - 202 + `image_id`：之前就超分过，直接给已有产物 id（**不重复跑**）；
    - 404：不是你的图 / 不存在；410：源图已过期；400：这张图本身就是超分产物；
    - 429：队列满（与出图同一条口径）；冻结账号 403 由 `ActiveAccountDep` 挡下。
    """

    runtime = get_runtime(request)
    try:
        submitted = runtime.tasks.submit_upscale(image_id, owner_id=account.id)
    except ImageNotFound as exc:
        raise image_not_found(image_id) from exc
    except ImageGone as exc:
        raise image_gone(image_id) from exc
    except UpscaleNotAllowed as exc:
        raise ApiError(
            ErrorCode.E_BAD_REQUEST,
            "这张图是超分产物，不能再次超分",
            detail={"image_id": image_id},
        ) from exc
    if submitted.image_id is not None:
        return UpscaleResponse(image_id=submitted.image_id)
    task = submitted.task
    assert task is not None
    queue = runtime.tasks.queue_status(task)
    return UpscaleResponse(
        task_id=task.id,
        queue_position=queue.position,
        estimated_wait_s=queue.estimated_wait_s,
    )


@router.get("/images/{image_id}", summary="取展示图（WEBP，需要登录）")
def get_display_image(image_id: int, request: Request, account: AccountDep) -> Response:
    runtime = get_runtime(request)
    try:
        payload = runtime.image_library.read_display(image_id, account.id)
    except ImageNotFound as exc:
        raise image_not_found(image_id) from exc
    except ImageGone as exc:
        raise image_gone(image_id) from exc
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
        raise image_not_found(image_id) from exc
    except ImageGone as exc:
        raise image_gone(image_id) from exc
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
        raise image_not_found(image_id) from exc

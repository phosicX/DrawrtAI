"""作品墙公开路由（#74 / #75）：列表、详情、作品图片副本，以及作者自行下架。

三条红线写在这里（docs/api.md §5.3 / ADR-0007 §6）：

- **公开面没有下载端点**：只有 `GET /api/works/{id}/image`，返回作品自己的公开副本，
  不是源图，也没有 `Content-Disposition: attachment`；
- **未通过 / 已下架 / 不存在统一 404**，对游客与登录用户一视同仁（不泄露存在性）；
  唯一例外是下架后的属主与管理员：他们仍能读到详情与副本（追溯自己下架了什么），
  其余人（含未登录）看到的是同一种 404；
- **隐藏提示词的作品连作者也拿不到提示词**：`positive_prompt` / `negative_prompt` 为 null，
  页面显示「作者未公开参数」而不是回填（ADR-0007 §6）。

详情对游客开放，登录与否只影响 `is_owner`（决定页面给不给「下架作品」按钮）。
下架立即生效：作者下架自己的作品（`POST /api/works/{id}/offline`，无需理由），
管理员强制下架在 `POST /api/admin/works/{id}/offline`（理由必填，见 `app.api.review`）。
"""

from __future__ import annotations

from fastapi import APIRouter, Query, Request
from fastapi.responses import Response

from app.api.deps import ActiveAccountDep, OptionalAccountDep, get_runtime
from app.api.serializers import work_detail_info, work_info
from app.core.errors import ApiError, ErrorCode
from app.models.api import WorkDetailResponse, WorkListResponse
from app.services.works import PAGE_SIZE, WorkNotFound

router = APIRouter()


@router.get("/works", response_model=WorkListResponse, summary="作品墙（公开，通过时间倒序）")
def list_works(
    request: Request,
    page: int = Query(1, ge=1, description=f"页码，从 1 开始；每页 {PAGE_SIZE} 条"),
) -> WorkListResponse:
    """游客可读；只列已通过且未下架的作品，通过时间倒序。"""

    runtime = get_runtime(request)
    result = runtime.works.list_public(page=page)
    return WorkListResponse(
        works=[work_info(item) for item in result.works],
        total=result.total,
        page=result.page,
        page_size=result.page_size,
    )


@router.get(
    "/works/{work_id}",
    response_model=WorkDetailResponse,
    summary="作品详情（公开，不含下载地址）",
)
def get_work(work_id: int, request: Request, viewer: OptionalAccountDep) -> WorkDetailResponse:
    """游客可读；不存在 / 未通过 / 已下架对游客与他人统一 404，属主与管理员可追溯。

    登录用户多一个 `is_owner`（作者本人为 true），其余字段与游客完全一致：
    隐藏提示词的作品，作者这里也只有 null——参数是可以公开或隐藏的，不是私有的。
    属主与管理员看已下架作品时，`offline_at` / `offline_reason` 有值。
    """

    runtime = get_runtime(request)
    try:
        item = runtime.works.get_public(work_id, viewer=viewer)
    except WorkNotFound as exc:
        raise _not_found(work_id) from exc
    return WorkDetailResponse(work=work_detail_info(item))


@router.get("/works/{work_id}/image", summary="作品公开副本（公开，无下载端点）")
def get_work_image(
    work_id: int, request: Request, viewer: OptionalAccountDep
) -> Response:
    """作品自己的公开副本（WEBP）；不存在 / 未通过 / 已下架对游客与他人统一 404。

    已下架的作品只有属主与管理员还能取到（追溯用），其余人 404。
    """

    runtime = get_runtime(request)
    try:
        payload = runtime.works.read_image(work_id, viewer=viewer)
    except WorkNotFound as exc:
        raise _not_found(work_id) from exc
    return Response(content=payload, media_type="image/webp")


@router.post(
    "/works/{work_id}/offline",
    response_model=WorkDetailResponse,
    summary="下架自己的作品（作者，立即生效，无需理由）",
)
def take_own_work_offline(
    work_id: int, request: Request, account: ActiveAccountDep
) -> WorkDetailResponse:
    """只能下架自己的作品；别人的与不存在的都回 404（防枚举，ADR-0006 §4）。

    冻结账号不能下架：冻结期间对公开面的改动走管理员（ADR-0007 §4）。
    成功时回下架后的详情（`offline_at` 已写入、`offline_reason` 为 null），
    同时给作者自己发一条 `work_review` 消息（与通过 / 拒绝同一种 kind）。
    """

    runtime = get_runtime(request)
    try:
        item = runtime.works.take_offline(work_id, account_id=account.id, as_admin=False)
    except WorkNotFound as exc:
        raise _not_found(work_id) from exc
    return WorkDetailResponse(work=work_detail_info(item))


def _not_found(work_id: int) -> ApiError:
    """作品不存在 / 已下架：与图片副本同一种 404（不区分「没有」与「下架了」）。"""

    return ApiError(ErrorCode.E_NOT_FOUND, detail={"work_id": work_id})
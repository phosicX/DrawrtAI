"""作品墙公开路由（#74）：游客可读的列表与作品自己的图片副本。

两条红线写在这里（docs/api.md §5.3 / ADR-0007 §6）：

- **公开面没有下载端点**：只有 `GET /api/works/{id}/image`，返回作品自己的公开副本，
  不是源图，也没有 `Content-Disposition: attachment`；
- **未通过 / 已下架 / 不存在统一 404**，对游客与登录用户一视同仁（不泄露存在性）。
"""

from __future__ import annotations

from fastapi import APIRouter, Query, Request
from fastapi.responses import Response

from app.api.deps import get_runtime
from app.api.serializers import work_info
from app.core.errors import ApiError, ErrorCode
from app.models.api import WorkListResponse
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


@router.get("/works/{work_id}/image", summary="作品公开副本（公开，无下载端点）")
def get_work_image(work_id: int, request: Request) -> Response:
    """作品自己的公开副本（WEBP）；不存在 / 未通过 / 已下架统一 404。"""

    runtime = get_runtime(request)
    try:
        payload = runtime.works.read_image(work_id)
    except WorkNotFound as exc:
        raise ApiError(ErrorCode.E_NOT_FOUND, detail={"work_id": work_id}) from exc
    return Response(content=payload, media_type="image/webp")
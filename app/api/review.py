"""发布审批路由（#74）：待审列表 / 详情 / 审阅图 / 通过 / 拒绝。

所有权与状态机都在 `app.services.publication.PublicationReview`；路由只翻译异常。
权限由 `AdminDep` 统一守：游客 401、非管理员 403、冻结管理员 403（ADR-0006 §6）。

**没有按用户浏览图库的端点**，也没有"看任意一张图"的入口：管理员能看到的图片只有
`pending` 投稿的审阅副本（ADR-0007 §5）。
"""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Query, Request
from fastapi.responses import Response

from app.api.deps import AdminDep, get_runtime
from app.api.serializers import (
    review_submission_info,
    review_submission_summary,
    work_detail_info,
)
from app.core.errors import ApiError, ErrorCode
from app.models.api import (
    OfflineWorkRequest,
    RejectSubmissionRequest,
    ReviewSubmissionListResponse,
    ReviewSubmissionResponse,
    WorkDetailResponse,
)
from app.services.images import ImageGone
from app.services.submissions import SubmissionInvalid, SubmissionNotFound
from app.services.works import WorkNotFound

router = APIRouter()


@router.get(
    "/admin/submissions",
    response_model=ReviewSubmissionListResponse,
    summary="待审投稿列表（仅管理员）",
)
def list_pending_submissions(
    request: Request,
    admin: AdminDep,
    status: Literal["pending"] = Query(
        "pending", description="只接受 pending：审批队列只列待审投稿"
    ),
) -> ReviewSubmissionListResponse:
    """最早提交的在前；只含 `pending`，不提供按用户浏览图片的能力。"""

    runtime = get_runtime(request)
    items = runtime.publication.list_pending(status=status)
    return ReviewSubmissionListResponse(
        submissions=[review_submission_summary(item) for item in items],
        total=len(items),
    )


@router.get(
    "/admin/submissions/{submission_id}",
    response_model=ReviewSubmissionResponse,
    summary="单条投稿的审阅详情（仅管理员）",
)
def get_review_submission(
    submission_id: int, request: Request, admin: AdminDep
) -> ReviewSubmissionResponse:
    """标题描述 + 审阅图 + 投稿时的元数据快照；**只取待审投稿**，其余状态一律 404。"""

    runtime = get_runtime(request)
    try:
        item = runtime.publication.get(submission_id)
    except SubmissionNotFound as exc:
        raise _not_found(submission_id) from exc
    return ReviewSubmissionResponse(submission=review_submission_info(item))


@router.get("/admin/submissions/{submission_id}/image", summary="审阅图（仅 pending，仅管理员）")
def get_review_image(
    submission_id: int, request: Request, admin: AdminDep
) -> Response:
    """审阅副本的字节直拷；非 pending / 不存在统一 404。"""

    runtime = get_runtime(request)
    try:
        payload = runtime.publication.read_review_image(submission_id)
    except SubmissionNotFound as exc:
        raise _not_found(submission_id) from exc
    return Response(content=payload, media_type="image/webp")


@router.post(
    "/admin/submissions/{submission_id}/approve",
    response_model=ReviewSubmissionResponse,
    summary="通过投稿并生成作品（仅管理员）",
)
def approve_submission(
    submission_id: int, request: Request, admin: AdminDep
) -> ReviewSubmissionResponse:
    """生成作品快照、把审阅副本 move 到作品目录、发一条 `work_review` 消息。

    - 404：投稿不存在；403：这是管理员自己的投稿；
    - 400：不是 `pending`（已审过不能再审，审计不可改写）；
    - 410：审阅副本已经不在（没有公开图就不能通过）。
    """

    runtime = get_runtime(request)
    try:
        item = runtime.publication.approve(submission_id, admin.id)
    except SubmissionNotFound as exc:
        raise _not_found(submission_id) from exc
    except SubmissionInvalid as exc:
        raise ApiError(ErrorCode.E_BAD_REQUEST, str(exc)) from exc
    except ImageGone as exc:
        raise ApiError(
            ErrorCode.E_IMAGE_GONE,
            "审阅副本已不存在，不能通过这条投稿",
            detail={"submission_id": submission_id},
        ) from exc
    return ReviewSubmissionResponse(submission=review_submission_info(item))


@router.post(
    "/admin/submissions/{submission_id}/reject",
    response_model=ReviewSubmissionResponse,
    summary="拒绝投稿（理由必填，仅管理员）",
)
def reject_submission(
    submission_id: int,
    payload: RejectSubmissionRequest,
    request: Request,
    admin: AdminDep,
) -> ReviewSubmissionResponse:
    """拒绝理由必填、去首尾空白后 ≤200 字；写审计并发一条 `work_review` 消息。"""

    runtime = get_runtime(request)
    try:
        item = runtime.publication.reject(submission_id, admin.id, reason=payload.reason)
    except SubmissionNotFound as exc:
        raise _not_found(submission_id) from exc
    except SubmissionInvalid as exc:
        raise ApiError(ErrorCode.E_BAD_REQUEST, str(exc)) from exc
    return ReviewSubmissionResponse(submission=review_submission_info(item))


@router.post(
    "/admin/works/{work_id}/offline",
    response_model=WorkDetailResponse,
    summary="强制下架作品（理由必填，仅管理员）",
)
def force_work_offline(
    work_id: int,
    payload: OfflineWorkRequest,
    request: Request,
    admin: AdminDep,
) -> WorkDetailResponse:
    """管理员强制下架：理由必填、去首尾空白后 ≤200（ADR-0007 §5）。

    - 404：作品不存在或已经下架（动作没有对象）；
    - 400：理由为空 / 超过 200 字；
    - 生效后立即离开作品墙，并给作者发一条 `work_review` 消息（作者已注销则没有收信人）；
    - **没有恢复上架的入口**：这张票只做「下架」，恢复不在 #75 的范围里。
    """

    runtime = get_runtime(request)
    try:
        item = runtime.works.take_offline(
            work_id, account_id=admin.id, as_admin=True, reason=payload.reason
        )
    except WorkNotFound as exc:
        raise _not_found_work(work_id) from exc
    return WorkDetailResponse(work=work_detail_info(item))


def _not_found(submission_id: int) -> ApiError:
    return ApiError(ErrorCode.E_NOT_FOUND, detail={"submission_id": submission_id})


def _not_found_work(work_id: int) -> ApiError:
    return ApiError(ErrorCode.E_NOT_FOUND, detail={"work_id": work_id})

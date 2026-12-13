"""投稿：从资产进待审 / 我的投稿 / 撤回（#73）。

口径（ADR-0007 §1–§5）：

- 只有**当前在资产里**的自产图能投；别人的资产、不存在的资产同回 `404 E_NOT_FOUND`；
- 每用户 pending ≤5、approved ≤20，同一资产同时只能有一条 pending / approved
  → `409 E_SUBMIT_LIMIT`；
- 同一资产累计投稿次数（撤回、被拒都算，#84）到顶 → `409`，`reason="attempts"`；
- 同一资产累计被拒 3 次后锁定（`409`，`reason="locked"`）；被拒后重投必须改标题或描述 → `400`；
- 标题 / 描述过 L1：命中 → `422 E_BLOCKED_TEXT`，不建行、不耗次数；
- 管理员不能投稿 → `403 E_FORBIDDEN`；冻结账号不能写 → `403 E_ACCOUNT_FROZEN`。

路由只翻译异常；归属、计数、状态机与审阅副本都在 `app.services.submissions.SubmissionService`。
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, Request

from app.api.deps import AccountDep, ActiveAccountDep, get_runtime
from app.api.serializers import submission_info
from app.core.errors import ApiError, ErrorCode
from app.models.api import (
    CreateSubmissionRequest,
    SubmissionListResponse,
    SubmissionResponse,
)
from app.services.submissions import (
    SubmissionAssetGone,
    SubmissionAssetNotFound,
    SubmissionInvalid,
    SubmissionLimit,
    SubmissionNotFound,
)

logger = logging.getLogger("drawrtai")

router = APIRouter()


@router.post(
    "/submissions",
    response_model=SubmissionResponse,
    status_code=201,
    summary="从资产投稿（需要登录）",
)
def create_submission(
    payload: CreateSubmissionRequest, request: Request, account: ActiveAccountDep
) -> SubmissionResponse:
    """把资产里的一张图送审；成功即 `pending`，并在 `var/works/pending/` 留一份审阅副本。"""

    runtime = get_runtime(request)
    try:
        item = runtime.submissions.create(
            account.id,
            role=account.role,
            asset_id=payload.asset_id,
            title=payload.title,
            description=payload.description,
            hide_prompt=payload.hide_prompt,
        )
    except SubmissionAssetNotFound as exc:
        raise ApiError(
            ErrorCode.E_NOT_FOUND, detail={"asset_id": payload.asset_id}
        ) from exc
    except SubmissionAssetGone as exc:
        raise ApiError(
            ErrorCode.E_IMAGE_GONE, detail={"asset_id": payload.asset_id}
        ) from exc
    except SubmissionInvalid as exc:
        raise ApiError(ErrorCode.E_BAD_REQUEST, str(exc)) from exc
    except SubmissionLimit as exc:
        raise ApiError(
            ErrorCode.E_SUBMIT_LIMIT,
            detail={"reason": exc.reason, "max": exc.maximum},
        ) from exc
    return SubmissionResponse(submission=submission_info(item))


@router.get("/submissions", response_model=SubmissionListResponse, summary="我的投稿（需要登录）")
def list_submissions(request: Request, account: AccountDep) -> SubmissionListResponse:
    """当前用户的全部投稿，最新在前；冻结账号仍可读，别人的投稿不会出现。"""

    runtime = get_runtime(request)
    items = runtime.submissions.list_for_owner(account.id)
    return SubmissionListResponse(submissions=[submission_info(item) for item in items])


@router.post(
    "/submissions/{submission_id}/withdraw",
    response_model=SubmissionResponse,
    summary="撤回待审投稿（需要登录）",
)
def withdraw_submission(
    submission_id: int, request: Request, account: ActiveAccountDep
) -> SubmissionResponse:
    """只允许 `pending → withdrawn`；已经撤回的重复请求成功（幂等），其它状态 400。"""

    runtime = get_runtime(request)
    try:
        item = runtime.submissions.withdraw(submission_id, account.id)
    except SubmissionNotFound as exc:
        raise ApiError(
            ErrorCode.E_NOT_FOUND, detail={"submission_id": submission_id}
        ) from exc
    except SubmissionInvalid as exc:
        raise ApiError(ErrorCode.E_BAD_REQUEST, str(exc)) from exc
    return SubmissionResponse(submission=submission_info(item))

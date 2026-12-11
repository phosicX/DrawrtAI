"""管理端路由：用户列表、冻结 / 解冻（#51，ADR-0006 §6）。

所有端点都挂在 `/api/admin` 下，统一走 `AdminDep`：非 admin → `E_FORBIDDEN`，
冻结的 admin → `E_ACCOUNT_FROZEN`，未登录 → `E_AUTH_REQUIRED`。
"""

from __future__ import annotations

from fastapi import APIRouter, Query, Request

from app.api.deps import AdminDep, get_runtime
from app.api.serializers import admin_user_info
from app.core.errors import ApiError, ErrorCode
from app.models.api import (
    AdminUserListResponse,
    AdminUserResponse,
    FreezeRequest,
)
from app.services.admin import PAGE_SIZE_DEFAULT, PAGE_SIZE_MAX

router = APIRouter()


@router.get(
    "/admin/users",
    response_model=AdminUserListResponse,
    summary="用户列表（分页，仅账号状态）",
)
def list_users(
    request: Request,
    admin: AdminDep,
    page: int = Query(1, description="页码，从 1 开始"),
    page_size: int = Query(PAGE_SIZE_DEFAULT, description=f"每页 1–{PAGE_SIZE_MAX} 条"),
) -> AdminUserListResponse:
    if page < 1 or not 1 <= page_size <= PAGE_SIZE_MAX:
        raise ApiError(
            ErrorCode.E_BAD_REQUEST,
            f"分页参数不合法：page ≥ 1，page_size 在 1–{PAGE_SIZE_MAX} 之间",
        )
    runtime = get_runtime(request)
    result = runtime.admin.list_users(page=page, page_size=page_size)
    return AdminUserListResponse(
        users=[admin_user_info(user) for user in result.users],
        total=result.total,
        page=result.page,
        page_size=result.page_size,
    )


@router.post(
    "/admin/users/{user_id}/freeze",
    response_model=AdminUserResponse,
    summary="冻结账号（必须带原因）",
)
def freeze_user(
    user_id: int,
    payload: FreezeRequest,
    request: Request,
    admin: AdminDep,
) -> AdminUserResponse:
    runtime = get_runtime(request)
    user = runtime.admin.freeze(actor_id=admin.id, user_id=user_id, reason=payload.reason)
    return AdminUserResponse(user=admin_user_info(user))


@router.post(
    "/admin/users/{user_id}/unfreeze",
    response_model=AdminUserResponse,
    summary="解冻账号",
)
def unfreeze_user(
    user_id: int,
    request: Request,
    admin: AdminDep,
) -> AdminUserResponse:
    runtime = get_runtime(request)
    user = runtime.admin.unfreeze(actor_id=admin.id, user_id=user_id)
    return AdminUserResponse(user=admin_user_info(user))
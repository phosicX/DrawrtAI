"""账号资料：改昵称 / 改密码（#47）。冻结账号两个都不许改（ADR-0006 §6）。

改密码会撤销该用户的**其它**会话，当前这条保留——改完不能把自己踢下线。
"""

from __future__ import annotations

from fastapi import APIRouter, Request

from app.api.deps import ActiveAccountDep, get_runtime
from app.api.serializers import user_info
from app.models.api import AuthResponse, NicknameUpdate, PasswordChange
from app.services.accounts import SESSION_COOKIE

router = APIRouter()


@router.patch("/account", response_model=AuthResponse, summary="改昵称")
def update_account(
    payload: NicknameUpdate,
    request: Request,
    account: ActiveAccountDep,
) -> AuthResponse:
    runtime = get_runtime(request)
    updated = runtime.accounts.change_nickname(account.id, payload.nickname)
    return AuthResponse(user=user_info(updated))


@router.post(
    "/account/password",
    status_code=204,
    summary="改密码（撤销其它会话，保留当前）",
)
def change_password(
    payload: PasswordChange,
    request: Request,
    account: ActiveAccountDep,
) -> None:
    runtime = get_runtime(request)
    runtime.accounts.change_password(
        account.id,
        current_password=payload.current_password,
        new_password=payload.new_password,
        keep_token=request.cookies.get(SESSION_COOKIE, ""),
    )
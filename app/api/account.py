"""账号资料：改昵称 / 改密码 / 注销（#47、#49）。冻结账号前两个不许改（ADR-0006 §6）。

改密码会撤销该用户的**其它**会话，当前这条保留——改完不能把自己踢下线。
注销是硬删除，冻结账号也能做：不能把人永久困在账号里。
"""

from __future__ import annotations

from fastapi import APIRouter, Request, Response

from app.api.deps import AccountDep, ActiveAccountDep, get_runtime
from app.api.serializers import user_info
from app.models.api import AccountDeletion, AuthResponse, NicknameUpdate, PasswordChange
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


@router.post(
    "/account/delete",
    status_code=204,
    summary="注销账号（硬删，需重输密码与确认词「删除」）",
)
def delete_account(
    payload: AccountDeletion,
    request: Request,
    response: Response,
    account: AccountDep,
) -> None:
    """注销是硬删除：用户行、图片行与文件、会话、消息一起没（ADR-0006 §5）。

    用 `AccountDep` 而不是 `ActiveAccountDep`：冻结账号也能注销自己（ADR-0006 §6）。
    """

    runtime = get_runtime(request)
    runtime.accounts.delete_account(
        account.id, password=payload.password, confirmation=payload.confirmation
    )
    response.delete_cookie(SESSION_COOKIE, path="/")
"""注册 / 登录 / 登出 / 当前用户（#47，ADR-0006 §2、§3）。

会话 token 只经 `Set-Cookie` 下发，**不进响应体**：前端拿不到它，XSS 也偷不走。
"""

from __future__ import annotations

from fastapi import APIRouter, Request, Response, status

from app.api.deps import AccountDep, get_runtime
from app.api.serializers import user_info
from app.models.api import AuthResponse, LoginRequest, RegisterRequest
from app.services.accounts import SESSION_COOKIE, cookie_kwargs

router = APIRouter()


def _set_session(request: Request, response: Response, token: str) -> None:
    runtime = get_runtime(request)
    response.set_cookie(
        SESSION_COOKIE,
        token,
        **cookie_kwargs(runtime.accounts.session_ttl),
    )


@router.post(
    "/auth/register",
    response_model=AuthResponse,
    status_code=status.HTTP_201_CREATED,
    summary="注册并登录",
)
def register(payload: RegisterRequest, request: Request, response: Response) -> AuthResponse:
    runtime = get_runtime(request)
    account, token = runtime.accounts.register(
        email=payload.email,
        password=payload.password,
        nickname=payload.nickname,
    )
    _set_session(request, response, token)
    return AuthResponse(user=user_info(account))


@router.post(
    "/auth/login",
    response_model=AuthResponse,
    summary="登录",
)
def login(payload: LoginRequest, request: Request, response: Response) -> AuthResponse:
    runtime = get_runtime(request)
    client = request.client
    ip = client.host if client is not None else ""
    account, token = runtime.accounts.login(
        email=payload.email,
        password=payload.password,
        ip=ip,
    )
    _set_session(request, response, token)
    return AuthResponse(user=user_info(account))


@router.post(
    "/auth/logout",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="登出（幂等）",
)
def logout(request: Request, response: Response) -> None:
    runtime = get_runtime(request)
    runtime.accounts.logout(request.cookies.get(SESSION_COOKIE, ""))
    response.delete_cookie(SESSION_COOKIE, path="/")


@router.get(
    "/auth/me",
    response_model=AuthResponse,
    summary="当前登录用户",
)
def current_user(account: AccountDep) -> AuthResponse:
    return AuthResponse(user=user_info(account))
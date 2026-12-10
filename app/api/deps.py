"""路由依赖：从 app.state 取运行时（测试可整体替换），并统一「取不到就 400」。

v0.2 起还负责「取不到当前用户就 401」：会话 cookie → 账号快照（ADR-0006 §3）。
"""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends, Request, Response

from app.core.errors import ApiError, ErrorCode
from app.services.accounts import SESSION_COOKIE, Account, cookie_kwargs
from app.services.queue import ImageRecord, Task
from app.services.runtime import Runtime


def get_runtime(request: Request) -> Runtime:
    runtime: Runtime = request.app.state.runtime
    return runtime


def require_task(runtime: Runtime, task_id: str) -> Task:
    task = runtime.tasks.get(task_id)
    if task is None:
        raise ApiError(ErrorCode.E_BAD_REQUEST, "任务不存在", detail={"task_id": task_id})
    return task


def require_image(runtime: Runtime, task_id: str, index: int) -> ImageRecord:
    record = runtime.tasks.find_image(task_id, index)
    if record is None:
        raise ApiError(
            ErrorCode.E_BAD_REQUEST,
            "任务或图片不存在",
            detail={"task_id": task_id, "index": index},
        )
    return record


def require_account(request: Request, response: Response) -> Account:
    """当前登录用户；没登录 / 会话过期一律 `E_AUTH_REQUIRED`（401）。

    成功时顺手把 cookie 续到 `now + 7 天`：浏览器端的 max-age 与库里的
    `expires_at` 一起滑动，两边不会一边过期一边有效（ADR-0006 §3）。
    """

    runtime = get_runtime(request)
    token = request.cookies.get(SESSION_COOKIE, "")
    account = runtime.accounts.resolve(token)
    if account is None:
        raise ApiError(ErrorCode.E_AUTH_REQUIRED)
    response.set_cookie(
        SESSION_COOKIE,
        token,
        **cookie_kwargs(runtime.accounts.session_ttl),
    )
    return account


def require_active_account(request: Request, response: Response) -> Account:
    """冻结账号只能读：需要写入的端点用这个依赖（ADR-0006 §6）。"""

    account = require_account(request, response)
    if account.frozen:
        raise ApiError(ErrorCode.E_ACCOUNT_FROZEN)
    return account


AccountDep = Annotated[Account, Depends(require_account)]
ActiveAccountDep = Annotated[Account, Depends(require_active_account)]
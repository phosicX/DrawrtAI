"""路由依赖：从 app.state 取运行时（测试可整体替换），并统一「取不到就 400」。

v0.2 起还负责「取不到当前用户就 401」：会话 cookie → 账号快照（ADR-0006 §3）。
"""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends, Request, Response

from app.core.errors import ApiError, ErrorCode
from app.services.accounts import SESSION_COOKIE, Account, cookie_kwargs
from app.services.queue import Task
from app.services.runtime import Runtime


def get_runtime(request: Request) -> Runtime:
    runtime: Runtime = request.app.state.runtime
    return runtime


def require_task(runtime: Runtime, task_id: str, owner_id: int) -> Task:
    """按任务号 + 属主取任务。

    别人的任务号与不存在的任务号回**同一种** 400：任务号是随机的，但"这个号存在"本身
    也是信息，不该靠状态码区分开（ADR-0006 §4 的防枚举口径）。
    """

    task = runtime.tasks.get(task_id)
    if task is None or task.owner_id != owner_id:
        raise ApiError(ErrorCode.E_BAD_REQUEST, "任务不存在", detail={"task_id": task_id})
    return task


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


def read_account(request: Request) -> Account | None:
    """当前登录用户（可选）：没登录时返回 `None`，不抛 401。

    只给"游客也能看、登录用户多一两个字段"的读取端点用（作品详情要标 `is_owner`）：
    不续 cookie（读端点不做会话滑动），冻结账号照样算登录——冻结只禁写，不禁读
    （ADR-0006 §6）。
    """

    token = request.cookies.get(SESSION_COOKIE, "")
    return get_runtime(request).accounts.peek(token)


def require_active_account(request: Request, response: Response) -> Account:
    """冻结账号只能读：需要写入的端点用这个依赖（ADR-0006 §6）。"""

    account = require_account(request, response)
    if account.frozen:
        raise ApiError(ErrorCode.E_ACCOUNT_FROZEN)
    return account


def require_admin(request: Request, response: Response) -> Account:
    """管理端依赖：必须是 admin，且账号没有被冻结（ADR-0006 §6）。

    冻结的 admin 也过不去：冻结是账号状态，和角色是两件事。
    """

    account = require_account(request, response)
    if account.role != "admin":
        raise ApiError(ErrorCode.E_FORBIDDEN)
    if account.frozen:
        raise ApiError(ErrorCode.E_ACCOUNT_FROZEN)
    return account


AccountDep = Annotated[Account, Depends(require_account)]
ActiveAccountDep = Annotated[Account, Depends(require_active_account)]
AdminDep = Annotated[Account, Depends(require_admin)]
OptionalAccountDep = Annotated[Account | None, Depends(read_account)]


def image_not_found(image_id: int) -> ApiError:
    """按图片 id 操作的 404：取图 / 收藏 / 详情 / 资产共用同一种回答（防枚举，ADR-0006 §4）。"""

    return ApiError(ErrorCode.E_NOT_FOUND, detail={"image_id": image_id})


def image_gone(image_id: int) -> ApiError:
    """行还在但像素已不可取回（过期 / 文件被清理）：410 `E_IMAGE_GONE`。"""

    return ApiError(ErrorCode.E_IMAGE_GONE, detail={"image_id": image_id})
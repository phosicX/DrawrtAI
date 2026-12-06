"""路由依赖：从 app.state 取运行时（测试可整体替换）。"""

from __future__ import annotations

from fastapi import Request

from app.core.errors import ApiError, ErrorCode
from app.services.queue import Task
from app.services.runtime import Runtime


def get_runtime(request: Request) -> Runtime:
    runtime: Runtime = request.app.state.runtime
    return runtime


def require_task(runtime: Runtime, task_id: str) -> Task:
    """取任务或抛稳定错误码；两个路由共用，避免各写一份 404 分支。"""

    task = runtime.tasks.get(task_id)
    if task is None:
        raise ApiError(ErrorCode.E_BAD_REQUEST, "任务不存在", detail={"task_id": task_id})
    return task
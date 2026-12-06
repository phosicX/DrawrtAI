"""路由依赖：从 app.state 取运行时（测试可整体替换），并统一「取不到就 400」。"""

from __future__ import annotations

from fastapi import Request

from app.core.errors import ApiError, ErrorCode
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
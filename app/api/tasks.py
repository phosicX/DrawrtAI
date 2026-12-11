"""任务查询：状态、排队位置、图片列表、失败原因。"""

from __future__ import annotations

from fastapi import APIRouter, Request

from app.api.deps import AccountDep, get_runtime, require_task
from app.api.serializers import task_response
from app.models.api import TaskResponse

router = APIRouter()


@router.get("/tasks/{task_id}", response_model=TaskResponse, summary="查询任务状态（需要登录）")
def get_task(task_id: str, request: Request, account: AccountDep) -> TaskResponse:
    runtime = get_runtime(request)
    task = require_task(runtime, task_id, account.id)
    return task_response(task, runtime.tasks.queue_status(task))
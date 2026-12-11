"""提交生成：入队后立刻返回任务号，客户端轮询 `/api/tasks/{task_id}`。

v0.2 起需要登录（#47）：未登录 401，冻结账号 403（ADR-0006 §4、§6）。
"""

from __future__ import annotations

from fastapi import APIRouter, Request, status

from app.api.deps import ActiveAccountDep, get_runtime
from app.api.serializers import rewritten_info
from app.models.api import GenerateRequest, GenerateResponse

router = APIRouter()


@router.post(
    "/generate",
    response_model=GenerateResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="提交一次生成任务（需要登录）",
)
def submit_generation(
    payload: GenerateRequest,
    request: Request,
    account: ActiveAccountDep,
) -> GenerateResponse:
    # 冻结账号在依赖层就被挡下（403），这里只关心 account 存在性。
    runtime = get_runtime(request)
    # 普通模式的改写在这里同步完成（任务层，见 #7）：失败直接 504，任务不会创建。
    task = runtime.tasks.submit(payload, owner_id=account.id)
    queue = runtime.tasks.queue_status(task)
    return GenerateResponse(
        task_id=task.id,
        status=task.status,
        queue_position=queue.position,
        estimated_wait_s=queue.estimated_wait_s,
        rewritten=rewritten_info(task.rewritten),
    )
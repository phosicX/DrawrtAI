"""队列概览（完整排队语义见 #8）。v0.2 起需要登录（ADR-0006 §4）。"""

from __future__ import annotations

from fastapi import APIRouter, Request

from app.api.deps import AccountDep, get_runtime
from app.models.api import QueueResponse

router = APIRouter()


@router.get("/queue", response_model=QueueResponse, summary="队列概览（需要登录）")
def get_queue(request: Request, _account: AccountDep) -> QueueResponse:
    # 概览是全站的等待/运行数，不按属主过滤；这里要的只是"你是登录用户"。
    tasks = get_runtime(request).tasks
    return QueueResponse(waiting=tasks.waiting_count(), running=tasks.running_count() > 0)
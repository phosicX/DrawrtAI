"""队列概览（完整排队语义见 #8）。"""

from __future__ import annotations

from fastapi import APIRouter, Request

from app.api.deps import get_runtime
from app.models.api import QueueResponse

router = APIRouter()


@router.get("/queue", response_model=QueueResponse, summary="队列概览")
def get_queue(request: Request) -> QueueResponse:
    tasks = get_runtime(request).tasks
    return QueueResponse(waiting=tasks.waiting_count(), running=tasks.running_count() > 0)
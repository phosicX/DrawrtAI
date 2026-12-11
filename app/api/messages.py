"""消息路由（#53，ADR-0006 §7）。

三个端点都走 `AccountDep` 而不是 `ActiveAccountDep`：**冻结账号也必须能看消息并标已读**，
否则用户看不到自己被冻结的原因。这里没有删除 / 清空端点——消息只随注销消失。
"""

from __future__ import annotations

from fastapi import APIRouter, Request

from app.api.deps import AccountDep, get_runtime
from app.api.serializers import message_info
from app.models.api import MessageListResponse, MessageReadRequest, UnreadResponse

router = APIRouter()


@router.get(
    "/messages",
    response_model=MessageListResponse,
    summary="我的消息（最新在前，带未读数）",
)
def list_messages(request: Request, account: AccountDep) -> MessageListResponse:
    runtime = get_runtime(request)
    result = runtime.messages.list_for(account.id)
    return MessageListResponse(
        messages=[message_info(item) for item in result.messages],
        unread=result.unread,
    )


@router.get(
    "/messages/unread",
    response_model=UnreadResponse,
    summary="未读消息数（导航角标）",
)
def unread_messages(request: Request, account: AccountDep) -> UnreadResponse:
    runtime = get_runtime(request)
    return UnreadResponse(unread=runtime.messages.unread_count(account.id))


@router.post(
    "/messages/read",
    response_model=UnreadResponse,
    summary="打开消息页：把本次看到的消息标已读",
)
def mark_messages_read(
    payload: MessageReadRequest,
    request: Request,
    account: AccountDep,
) -> UnreadResponse:
    runtime = get_runtime(request)
    remaining = runtime.messages.mark_read(account.id, payload.ids)
    return UnreadResponse(unread=remaining)

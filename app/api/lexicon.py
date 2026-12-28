"""词库路由（#105）：公开读、管理员增 / 改 / 软删（ADR-0009 §2–§3）。

读接口与登录无关；写接口统一走 `AdminDep`（未登录 401、非管理员 403、冻结管理员
`E_ACCOUNT_FROZEN`）。业务校验与版本递增都在 `LexiconService`。
"""

from __future__ import annotations

from fastapi import APIRouter, Request

from app.api.deps import AdminDep, get_runtime
from app.api.serializers import lexicon_tag_info
from app.core.errors import ApiError, ErrorCode
from app.models.api import (
    LexiconTagCreateRequest,
    LexiconTagListResponse,
    LexiconTagPatchRequest,
    LexiconTagResponse,
)
from app.services.lexicon import LexiconInvalid, LexiconNotFound

router = APIRouter()


@router.get(
    "/lexicon/tags",
    response_model=LexiconTagListResponse,
    summary="词库全部启用词条（公开）",
)
def list_lexicon_tags(request: Request) -> LexiconTagListResponse:
    """游客可读；返回当前版本与全部未软删词条（固定顺序：分类白名单顺序，再按 id）。"""

    runtime = get_runtime(request)
    result = runtime.lexicon.list_tags()
    return LexiconTagListResponse(
        version=result.version,
        tags=[lexicon_tag_info(item) for item in result.tags],
    )


@router.post(
    "/lexicon/tags",
    response_model=LexiconTagResponse,
    status_code=201,
    summary="新增词条（仅管理员）",
)
def create_lexicon_tag(
    payload: LexiconTagCreateRequest,
    request: Request,
    admin: AdminDep,
) -> LexiconTagResponse:
    """新增词条；空值 / 非法分类 / 重复 / 违禁词命中均回 400 `E_BAD_REQUEST`。"""

    runtime = get_runtime(request)
    try:
        item = runtime.lexicon.create(
            actor_id=admin.id,
            actor_nickname=admin.nickname,
            category=payload.category.value,
            en=payload.en,
            zh=payload.zh,
        )
    except LexiconInvalid as exc:
        raise ApiError(ErrorCode.E_BAD_REQUEST, str(exc)) from exc
    return LexiconTagResponse(tag=lexicon_tag_info(item))


@router.patch(
    "/lexicon/tags/{tag_id}",
    response_model=LexiconTagResponse,
    summary="编辑词条（仅管理员）",
)
def update_lexicon_tag(
    tag_id: str,
    payload: LexiconTagPatchRequest,
    request: Request,
    admin: AdminDep,
) -> LexiconTagResponse:
    """编辑分类 / 英文 / 中文；id 不变，中文别名不可编辑；至少提供一个字段。"""

    runtime = get_runtime(request)
    try:
        item = runtime.lexicon.update(
            tag_id,
            actor_id=admin.id,
            actor_nickname=admin.nickname,
            category=payload.category.value if payload.category is not None else None,
            en=payload.en,
            zh=payload.zh,
        )
    except LexiconInvalid as exc:
        raise ApiError(ErrorCode.E_BAD_REQUEST, str(exc)) from exc
    except LexiconNotFound as exc:
        raise _not_found(tag_id) from exc
    return LexiconTagResponse(tag=lexicon_tag_info(item))


@router.delete(
    "/lexicon/tags/{tag_id}",
    status_code=204,
    summary="软删词条（仅管理员）",
)
def delete_lexicon_tag(tag_id: str, request: Request, admin: AdminDep) -> None:
    """只写 `deleted_*` 与审计字段，行保留；已软删 / 不存在回 404，不再允许编辑。"""

    runtime = get_runtime(request)
    try:
        runtime.lexicon.delete(tag_id, actor_id=admin.id, actor_nickname=admin.nickname)
    except LexiconNotFound as exc:
        raise _not_found(tag_id) from exc


def _not_found(tag_id: str) -> ApiError:
    return ApiError(ErrorCode.E_NOT_FOUND, detail={"tag_id": tag_id})

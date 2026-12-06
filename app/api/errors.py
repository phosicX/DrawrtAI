"""错误码目录：前端启动时拉一次，避免在 JS 里复制第二份枚举。"""

from __future__ import annotations

from fastapi import APIRouter

from app.core.errors import catalogue
from app.models.api import ErrorCatalogueItem, ErrorCatalogueResponse

router = APIRouter()


@router.get("/errors", response_model=ErrorCatalogueResponse, summary="错误码表")
def list_errors() -> ErrorCatalogueResponse:
    return ErrorCatalogueResponse(
        errors=[ErrorCatalogueItem(**item) for item in catalogue()]
    )
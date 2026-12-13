"""资产：加入 / 移出 / 列表（#71）。

三个端点都只认**属主**，口径与图片端点一致：

- 没有这张图、或者这张图不是你的（含命中审核、从未落库的图）→ `404 E_NOT_FOUND`；
- 加入前就已经过保留期、像素已被清理 → `410 E_IMAGE_GONE`：不能靠加入资产把墓碑"复活"；
- 活跃资产达到 `ASSET_MAX` → `409 E_ASSET_FULL`；
- 冻结账号可以读、不能写（ADR-0006 §6 只拦写）→ `403 E_ACCOUNT_FROZEN`。

`PUT` 幂等（重复加入不新增条目），`DELETE` 只摘标记（图仍在历史里，并重新受保留期约束）。
路由只翻译异常，归属 / 过期 / 配额判定都在 `app.services.assets.AssetLibrary`。
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, Request

from app.api.deps import (
    AccountDep,
    ActiveAccountDep,
    get_runtime,
    image_gone,
    image_not_found,
)
from app.api.serializers import asset_info
from app.core.errors import ApiError, ErrorCode
from app.models.api import AssetListResponse, AssetResponse
from app.services.assets import AssetFull, AssetNotFound
from app.services.images import ImageGone, ImageNotFound

logger = logging.getLogger("drawrtai")

router = APIRouter()


@router.get("/assets", response_model=AssetListResponse, summary="我的资产（需要登录）")
def list_assets(request: Request, account: AccountDep) -> AssetListResponse:
    """当前在资产里的图，最新加入在前；游客 401，冻结账号仍可看，别人的图不会出现。"""

    runtime = get_runtime(request)
    items = runtime.assets.list_assets(account.id)
    return AssetListResponse(assets=[asset_info(item) for item in items])


@router.put(
    "/assets/{image_id}",
    response_model=AssetResponse,
    summary="加入资产（需要登录，幂等）",
)
def add_asset(image_id: int, request: Request, account: ActiveAccountDep) -> AssetResponse:
    """把一张自产图标记成资产；重复加入成功且不新增条目。"""

    runtime = get_runtime(request)
    try:
        item = runtime.assets.add(image_id, account.id)
    except ImageNotFound as exc:
        raise image_not_found(image_id) from exc
    except ImageGone as exc:
        raise image_gone(image_id) from exc
    except AssetNotFound as exc:
        # 服务层在"图片刚被并发硬删"时抛它（FK 竞态 / 标记行找不到图片行）：结论同"没有这张图"，
        # 不能让它落到全局兜底变成 503 E_COMFY_DOWN（交叉审 B1）。
        raise image_not_found(image_id) from exc
    except AssetFull as exc:
        raise ApiError(
            ErrorCode.E_ASSET_FULL,
            detail={"image_id": image_id, "max": runtime.settings.asset_max},
        ) from exc
    return AssetResponse(asset=asset_info(item))


@router.delete(
    "/assets/{image_id}",
    status_code=204,
    summary="移出资产（只摘标记，不删图，需要登录）",
)
def remove_asset(image_id: int, request: Request, account: ActiveAccountDep) -> None:
    """摘掉资产标记：图仍在历史里，并立刻重新受保留期约束（可能当场就 410）。"""

    runtime = get_runtime(request)
    try:
        runtime.assets.remove(image_id, account.id)
    except AssetNotFound as exc:
        raise image_not_found(image_id) from exc
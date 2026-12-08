"""模型清单：前端据此渲染「类型 → 模型 → 分辨率」选择器（#3）。

数据只来自 `docs/model.yaml`（启动时已解析并校验），路由本身不含任何模型知识。
"""

from __future__ import annotations

from fastapi import APIRouter, Request

from app.api.deps import get_runtime
from app.models.api import (
    ModelDefaultsInfo,
    ModelInfo,
    ModelsResponse,
    ModelTypeInfo,
    ResolutionInfo,
)
from app.models.sampling import SAMPLERS, SCHEDULERS

router = APIRouter()


@router.get("/models", response_model=ModelsResponse, summary="模型清单")
def list_models(request: Request) -> ModelsResponse:
    catalogue = get_runtime(request).models
    return ModelsResponse(
        samplers=list(SAMPLERS),
        schedulers=list(SCHEDULERS),
        types=[
            ModelTypeInfo(
                type=entry.type,
                resolutions=[
                    ResolutionInfo(width=item.width, height=item.height)
                    for item in entry.resolutions
                ],
                models=[
                    ModelInfo(
                        name=model.name,
                        paint_style=model.paint_style,
                        web_url=model.web_url,
                        defaults=ModelDefaultsInfo(**model.defaults.model_dump()),
                    )
                    for model in entry.models
                ],
            )
            for entry in catalogue.types
        ]
    )
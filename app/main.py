"""FastAPI 入口：一个进程同时提供 API 与静态前端（ADR-0001）。"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from app import __version__
from app.api import router as api_router
from app.core.config import REPO_ROOT, Settings
from app.core.errors import ApiError, ErrorCode
from app.services.runtime import Runtime
from app.services.text_gate import TextReviewer

STATIC_DIR = REPO_ROOT / "static"
# `/?task=` / `/?reuse=` / `/?reuse_work=` 是首页拆分前文生图页的深链接形状（#35 / #52 / #75），
# 拆分后统一跳回 `/index.html`，已分享的地址不失效。
LEGACY_GENERATE_QUERY = ("task", "reuse", "reuse_work")
#: 静态前端统一的缓存口径（#96）：每次都回源校验，不在浏览器里压着旧文件。
REVALIDATE = "no-cache"
logger = logging.getLogger("drawrtai")


class NoCacheStaticFiles(StaticFiles):
    """静态前端带 `Cache-Control: no-cache`（#96）。

    `no-cache` 不是"不缓存"：文件没变时仍走 304，能省的流量照省。它只保证浏览器**用之前**
    回源校验一次——发版后不会出现"`space.html` 是新的、`/js/api.js` 还是旧的"，那种半旧
    模块图会让整页脚本因为缺少具名导出而白屏（`does not provide an export named ...`）。

    静态文件是部署时一次性换掉的（没有构建链、文件名不带指纹），所以只在发版那一刻需要重新
    校验；`/api/*` 不走这里，动态响应不受影响。
    """

    async def get_response(self, path: str, scope: Any) -> Response:
        response = await super().get_response(path, scope)
        # 404 由父类抛异常走错误处理；这里只给真正交付的响应加头（含 304）。
        response.headers["Cache-Control"] = REVALIDATE
        return response


def create_app(
    settings: Settings | None = None, *, reviewer: TextReviewer | None = None
) -> FastAPI:
    """应用工厂：测试传入指向假服务的 Settings，生产走 `.env`。

    `reviewer` 用于在客户端处注入云端复核的替身（issue #1 的 Testing Decisions）；
    不传就按 `.env` 里的 key 决定是否启用云端复核。
    """

    resolved = settings if settings is not None else Settings.from_env()
    runtime = Runtime(resolved, reviewer=reviewer)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        try:
            # 启动失败（数据库不可用 / 缺表 / 模板损坏）必须抛出：服务拒绝启动，
            # 而不是留下"页面能开、动作全 500"的半可用状态。
            runtime.start()
            yield
        finally:
            runtime.stop()

    app = FastAPI(
        title="DrawrtAI",
        version=__version__,
        summary="本机 ComfyUI 出图 + 云端 LLM 改写审核 + 串行任务队列",
        lifespan=lifespan,
    )
    app.state.runtime = runtime

    @app.exception_handler(ApiError)
    async def handle_api_error(_: Request, exc: ApiError) -> JSONResponse:
        return JSONResponse(status_code=exc.http_status, content=exc.to_payload())

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
        # 入参校验也走稳定错误体，不让 FastAPI 默认的 422 形状漏给前端。
        raw_errors: list[Any] = list(exc.errors())
        detail = [
            {
                "loc": ".".join(str(part) for part in error.get("loc", ())),
                "msg": str(error.get("msg", "")),
                "type": str(error.get("type", "")),
            }
            for error in raw_errors
        ]
        return JSONResponse(
            status_code=400,
            content=ApiError(ErrorCode.E_BAD_REQUEST, detail=detail).to_payload(),
        )

    @app.exception_handler(Exception)
    async def handle_unexpected(request: Request, exc: Exception) -> JSONResponse:
        # 八码里没有"内部错误"：生成侧不可用统一按 E_COMFY_DOWN 上报，绝不裸抛 500。
        # 为什么 v0.1 不新增 E_INTERNAL、以及日志如何区分故障类型，见 ADR-0004。
        logger.exception(
            "unhandled error at %s %s: %s",
            request.method,
            request.url.path,
            type(exc).__name__,
        )
        error = ApiError(ErrorCode.E_COMFY_DOWN, "服务内部错误，请稍后重试")
        return JSONResponse(status_code=error.http_status, content=error.to_payload())

    app.include_router(api_router)
    if STATIC_DIR.is_dir():
        @app.get("/", include_in_schema=False)
        async def home_page(request: Request) -> Response:
            """站点入口壳（#76）：`/` 是首页，文生图表单留在 `/index.html`。"""

            if any(key in request.query_params for key in LEGACY_GENERATE_QUERY):
                query = "?" + request.url.query if request.url.query else ""
                return RedirectResponse("/index.html" + query, status_code=307)
            # 首页由路由直接给文件（不是静态挂载），缓存口径与其它页面保持一致（#96）。
            return FileResponse(
                STATIC_DIR / "home.html",
                media_type="text/html",
                headers={"Cache-Control": REVALIDATE},
            )

        app.mount("/", NoCacheStaticFiles(directory=STATIC_DIR, html=True), name="static")
    return app


app = create_app()

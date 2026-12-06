"""路由依赖：从 app.state 取运行时（测试可整体替换）。"""

from __future__ import annotations

from fastapi import Request

from app.services.runtime import Runtime


def get_runtime(request: Request) -> Runtime:
    runtime: Runtime = request.app.state.runtime
    return runtime
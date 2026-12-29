"""云端 OpenAI 兼容 HTTP 的共享失败归类（#106）。

只产出稳定原因码与不含请求文本的 detail；LLM 文本请求（`llm.py`）与 embedding 请求
（`rag_embedding.py`）共用这一份口径，避免两处各自漂移。
"""

from __future__ import annotations

import json
from typing import Any

import httpx

# 失败原因码：只用于日志与降级判断，不含任何用户文本。
REASON_TIMEOUT = "timeout"
REASON_UNREACHABLE = "unreachable"
REASON_HTTP_ERROR = "http_error"
REASON_BAD_RESPONSE = "bad_response"
REASON_REJECTED = "rejected"
REASON_AUTH = "auth_error"

# 平台审核拦截的错误码（云端对所有请求都做审核，见 ADR-0002 背景）。
INSPECTION_FAILED_CODE = "data_inspection_failed"


def classify_http_failure(response: httpx.Response) -> tuple[str, str]:
    """把非 200 折成 `(reason, detail)`；detail 只含 HTTP 状态码与平台错误码。"""

    code = _error_code(response)
    detail = f"HTTP {response.status_code}" + (f" {code}" if code else "")
    if code == INSPECTION_FAILED_CODE:
        # 平台已经判定文本违规：没有任何"合规判定"可拿，按拦截走。
        return REASON_REJECTED, detail
    if response.status_code in (httpx.codes.UNAUTHORIZED, httpx.codes.FORBIDDEN):
        # 401/403 是配置问题；降级放行会让 key 失效变成永久静默降级。
        return REASON_AUTH, detail
    return REASON_HTTP_ERROR, detail


def _error_code(response: httpx.Response) -> str | None:
    """从错误体里取平台错误码（形状 `{"code": ...}` 或 `{"error": {"code": ...}}`）。"""

    try:
        body: Any = response.json()
    except (json.JSONDecodeError, ValueError):
        return None
    if not isinstance(body, dict):
        return None
    error = body.get("error")
    if isinstance(error, dict) and isinstance(error.get("code"), str):
        return error["code"]
    candidate = body.get("code")
    return candidate if isinstance(candidate, str) else None

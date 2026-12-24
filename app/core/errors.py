"""稳定错误码：**全项目唯一来源**。

前端不复制这张表，而是在启动时 `GET /api/errors` 拉一次（见 `app/api/errors.py`）；
测试直接从本模块导入 `ErrorCode`。新增/改名必须同时改：
`docs/api.md` 的错误码表、`tests/test_errors.py` 的期望集合（测试会守住一致性）。
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Any


class ErrorCode(StrEnum):
    """v0.3 的十五个错误码（v0.2 十三码 + `E_ASSET_FULL` / `E_SUBMIT_LIMIT`）。

    语义见 `docs/api.md` 与 `GLOSSARY.md`。`E_BLOCKED_IMG` 已随旧取图路由退役（#48）：
    命中图没有行、没有 id，按 id 取图只会 404（`E_NOT_FOUND`）。
    """

    E_BAD_REQUEST = "E_BAD_REQUEST"
    E_BLOCKED_TEXT = "E_BLOCKED_TEXT"
    E_QUEUE_FULL = "E_QUEUE_FULL"
    E_COMFY_DOWN = "E_COMFY_DOWN"
    E_REVIEW_DOWN = "E_REVIEW_DOWN"
    E_LLM_TIMEOUT = "E_LLM_TIMEOUT"
    E_IMAGE_GONE = "E_IMAGE_GONE"
    # ---- v0.2 账号与会话（#47，ADR-0006 §2）----
    E_AUTH_REQUIRED = "E_AUTH_REQUIRED"
    E_LOGIN_FAILED = "E_LOGIN_FAILED"
    E_ACCOUNT_FROZEN = "E_ACCOUNT_FROZEN"
    E_FORBIDDEN = "E_FORBIDDEN"
    E_NOT_FOUND = "E_NOT_FOUND"
    E_EMAIL_TAKEN = "E_EMAIL_TAKEN"
    # ---- v0.3 资产与投稿配额（#69，docs/plans/v0.3-plan.md §3）----
    E_ASSET_FULL = "E_ASSET_FULL"
    E_SUBMIT_LIMIT = "E_SUBMIT_LIMIT"


@dataclass(frozen=True, slots=True)
class ErrorSpec:
    """错误码对外的 HTTP 状态与默认用户文案。"""

    http_status: int
    message: str


ERROR_SPECS: dict[ErrorCode, ErrorSpec] = {
    ErrorCode.E_BAD_REQUEST: ErrorSpec(400, "请求参数不合法"),
    ErrorCode.E_BLOCKED_TEXT: ErrorSpec(422, "输入内容未通过文本审核"),
    ErrorCode.E_QUEUE_FULL: ErrorSpec(429, "队列已满，请稍后再试"),
    ErrorCode.E_COMFY_DOWN: ErrorSpec(503, "图像生成服务不可用"),
    ErrorCode.E_REVIEW_DOWN: ErrorSpec(503, "审核服务不可用，已拒绝放行"),
    ErrorCode.E_LLM_TIMEOUT: ErrorSpec(504, "提示词服务超时"),
    ErrorCode.E_IMAGE_GONE: ErrorSpec(410, "图片不存在或已过期"),
    ErrorCode.E_AUTH_REQUIRED: ErrorSpec(401, "请先登录"),
    ErrorCode.E_LOGIN_FAILED: ErrorSpec(401, "邮箱或密码不正确"),
    ErrorCode.E_ACCOUNT_FROZEN: ErrorSpec(403, "账号已被冻结，只能查看，不能操作"),
    ErrorCode.E_FORBIDDEN: ErrorSpec(403, "没有权限执行该操作"),
    ErrorCode.E_NOT_FOUND: ErrorSpec(404, "不存在或无权查看"),
    ErrorCode.E_EMAIL_TAKEN: ErrorSpec(409, "这个邮箱已经注册过了"),
    ErrorCode.E_ASSET_FULL: ErrorSpec(409, "资产已达上限，请先移出一些图片"),
    ErrorCode.E_SUBMIT_LIMIT: ErrorSpec(409, "投稿数量已达上限，或该资产已被锁定"),
}


def catalogue() -> list[dict[str, Any]]:
    """`GET /api/errors` 的返回体，按错误码字典序稳定排序。"""

    return [
        {
            "code": code.value,
            "http_status": ERROR_SPECS[code].http_status,
            "message": ERROR_SPECS[code].message,
        }
        for code in sorted(ERROR_SPECS, key=lambda item: item.value)
    ]


class ApiError(Exception):
    """业务异常：路由与服务层只抛它，异常处理器统一转成稳定错误体。"""

    def __init__(
        self,
        code: ErrorCode,
        message: str | None = None,
        *,
        detail: Any = None,
        http_status: int | None = None,
    ) -> None:
        spec = ERROR_SPECS[code]
        self.code = code
        self.message = message or spec.message
        self.detail = detail
        self.http_status = spec.http_status if http_status is None else http_status
        super().__init__(self.message)

    def to_payload(self) -> dict[str, Any]:
        error: dict[str, Any] = {"code": self.code.value, "message": self.message}
        if self.detail is not None:
            error["detail"] = self.detail
        return {"error": error}
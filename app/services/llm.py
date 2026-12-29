"""云端 LLM 的最小传输层：只做「发一条 OpenAI 兼容的 chat 请求，拿到一段文本」。

它不知道提示词长什么样，也不知道审核或改写要什么形状的答案——那些属于各自的嗓子眼
（`text_gate.py` 的云端复核、#7 的提示词改写）。失败一律折叠成 `LlmUnavailable(reason)`，
调用方据此决定是降级还是报错，绝不把 httpx 的异常类型漏到业务层。
"""

from __future__ import annotations

import json
from typing import Any

import httpx

from app.services.cloud_http import (
    REASON_AUTH,
    REASON_BAD_RESPONSE,
    REASON_HTTP_ERROR,
    REASON_REJECTED,
    REASON_TIMEOUT,
    REASON_UNREACHABLE,
    classify_http_failure,
)

__all__ = [
    "ChatClient",
    "LlmUnavailable",
    "REASON_AUTH",
    "REASON_BAD_RESPONSE",
    "REASON_HTTP_ERROR",
    "REASON_REJECTED",
    "REASON_TIMEOUT",
    "REASON_UNREACHABLE",
]


class LlmUnavailable(Exception):
    """云端 LLM 用不上：不可达、超时、返回看不懂。`reason` 是稳定原因码。"""

    def __init__(self, reason: str, detail: str = "") -> None:
        self.reason = reason
        self.detail = detail
        super().__init__(f"{reason}: {detail}" if detail else reason)


class ChatClient:
    """OpenAI 兼容的 `POST {base_url}/chat/completions` 客户端。"""

    def __init__(
        self,
        base_url: str,
        key: str,
        model: str,
        timeout_s: float,
        *,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._key = key
        self._model = model
        self._timeout_s = timeout_s
        self._transport = transport

    def complete(self, *, system: str, user: str) -> str:
        """发一条 system + user 的请求，返回助手文本；任何失败都抛 `LlmUnavailable`。"""

        payload = {
            "model": self._model,
            "temperature": 0,
            # 云审只要一个可解析的 JSON：thinking 会把 reasoning 混进 message.content，
            # 解析就飘（#27）。裸 httpx 直接放顶层；OpenAI SDK 的 extra_body 就是这一层。
            "enable_thinking": False,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
        }
        try:
            with httpx.Client(
                timeout=self._timeout_s,
                transport=self._transport,
                headers={
                    "Authorization": f"Bearer {self._key}",
                    "Content-Type": "application/json",
                },
            ) as client:
                response = client.post(f"{self._base_url}/chat/completions", json=payload)
        except httpx.TimeoutException as exc:
            raise LlmUnavailable(REASON_TIMEOUT, type(exc).__name__) from exc
        except httpx.HTTPError as exc:
            raise LlmUnavailable(REASON_UNREACHABLE, type(exc).__name__) from exc

        if response.status_code != httpx.codes.OK:
            raise _http_failure(response)
        return _assistant_text(response)


def _http_failure(response: httpx.Response) -> LlmUnavailable:
    """把非 200 折成原因码。平台审核拦截与 key 失效各有各的码，不能都算"不可达"。"""

    reason, detail = classify_http_failure(response)
    return LlmUnavailable(reason, detail)


def _assistant_text(response: httpx.Response) -> str:
    try:
        body: Any = response.json()
    except json.JSONDecodeError as exc:
        raise LlmUnavailable(REASON_BAD_RESPONSE, "响应不是 JSON") from exc
    choices = body.get("choices") if isinstance(body, dict) else None
    if not isinstance(choices, list) or not choices:
        raise LlmUnavailable(REASON_BAD_RESPONSE, "响应里没有 choices")
    message = choices[0].get("message") if isinstance(choices[0], dict) else None
    content = message.get("content") if isinstance(message, dict) else None
    if not isinstance(content, str):
        raise LlmUnavailable(REASON_BAD_RESPONSE, "choices[0] 里没有文本内容")
    return content

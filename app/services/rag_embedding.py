"""Embedding 客户端（#106）：只做 `POST {base}/embeddings` 与结果校验。

与 `app.services.llm.ChatClient` 同一套路：失败折叠成 `EmbeddingUnavailable(reason)`，
调用方据此决定降级（检索退关键词）；detail 只写类型 / HTTP 状态码，绝不带请求文本。
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any, Protocol

import httpx

from app.services.cloud_http import (
    REASON_BAD_RESPONSE,
    REASON_TIMEOUT,
    REASON_UNREACHABLE,
    classify_http_failure,
)

#: 单次 `/embeddings` 请求最多带多少条文本；云端批量上限没有写进契约，这里保守分批。
EMBEDDING_BATCH_SIZE = 10


class EmbeddingUnavailable(Exception):
    """embedding 用不上：不可达、超时、返回看不懂或被平台拦截。"""

    def __init__(self, reason: str, detail: str = "") -> None:
        self.reason = reason
        self.detail = detail
        super().__init__(f"{reason}: {detail}" if detail else reason)


class EmbeddingProvider(Protocol):
    """可注入的 embedding 实现：测试用确定性假实现替换真实 HTTP 客户端。"""

    def embed(self, texts: Sequence[str]) -> list[list[float]]: ...


class EmbeddingClient:
    """OpenAI 兼容的 `POST {base_url}/embeddings` 客户端。"""

    def __init__(
        self,
        base_url: str,
        key: str,
        model: str,
        timeout_s: float,
        *,
        transport: httpx.BaseTransport | None = None,
        batch_size: int = EMBEDDING_BATCH_SIZE,
    ) -> None:
        if batch_size <= 0:
            raise ValueError("batch_size 必须是正整数")
        self._base_url = base_url.rstrip("/")
        self._key = key
        self._model = model
        self._timeout_s = timeout_s
        self._transport = transport
        self._batch_size = batch_size

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        """按批请求 embedding；返回顺序与 `texts` 一一对应。"""

        if not texts:
            return []
        vectors: list[list[float]] = []
        items = list(texts)
        for start in range(0, len(items), self._batch_size):
            chunk = items[start : start + self._batch_size]
            vectors.extend(self._embed_batch(chunk))
        return vectors

    def embed_query(self, text: str) -> list[float]:
        vectors = self.embed([text])
        if len(vectors) != 1:
            raise EmbeddingUnavailable(REASON_BAD_RESPONSE, "embedding count")
        return vectors[0]

    def _embed_batch(self, texts: list[str]) -> list[list[float]]:
        payload = {"model": self._model, "input": texts}
        try:
            with httpx.Client(
                timeout=self._timeout_s,
                transport=self._transport,
                headers={
                    "Authorization": f"Bearer {self._key}",
                    "Content-Type": "application/json",
                },
            ) as client:
                response = client.post(f"{self._base_url}/embeddings", json=payload)
        except httpx.TimeoutException as exc:
            raise EmbeddingUnavailable(REASON_TIMEOUT, type(exc).__name__) from exc
        except httpx.HTTPError as exc:
            raise EmbeddingUnavailable(REASON_UNREACHABLE, type(exc).__name__) from exc

        if response.status_code != httpx.codes.OK:
            reason, detail = classify_http_failure(response)
            raise EmbeddingUnavailable(reason, detail)
        return _parse_embeddings(response, expected_count=len(texts))


def _parse_embeddings(response: httpx.Response, *, expected_count: int) -> list[list[float]]:
    try:
        body: Any = response.json()
    except json.JSONDecodeError as exc:
        raise EmbeddingUnavailable(REASON_BAD_RESPONSE, "响应不是 JSON") from exc
    data = body.get("data") if isinstance(body, dict) else None
    if not isinstance(data, list):
        raise EmbeddingUnavailable(REASON_BAD_RESPONSE, "响应里没有 data")

    by_index: dict[int, list[float]] = {}
    for item in data:
        if not isinstance(item, dict):
            raise EmbeddingUnavailable(REASON_BAD_RESPONSE, "data 项不是对象")
        index = item.get("index")
        embedding = item.get("embedding")
        if not isinstance(index, int) or isinstance(index, bool):
            raise EmbeddingUnavailable(REASON_BAD_RESPONSE, "embedding index 不合法")
        if index in by_index or index < 0 or index >= expected_count:
            raise EmbeddingUnavailable(REASON_BAD_RESPONSE, "embedding index 越界或重复")
        by_index[index] = _vector(embedding)

    if len(by_index) != expected_count:
        raise EmbeddingUnavailable(REASON_BAD_RESPONSE, "embedding 数量与请求不匹配")
    vectors = [by_index[index] for index in range(expected_count)]
    dimensions = {len(vector) for vector in vectors}
    if len(dimensions) > 1:
        raise EmbeddingUnavailable(REASON_BAD_RESPONSE, "embedding 维度不一致")
    return vectors


def _vector(raw: Any) -> list[float]:
    if not isinstance(raw, list) or not raw:
        raise EmbeddingUnavailable(REASON_BAD_RESPONSE, "embedding 不是非空数组")
    vector: list[float] = []
    for value in raw:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise EmbeddingUnavailable(REASON_BAD_RESPONSE, "embedding 含非数字")
        vector.append(float(value))
    return vector

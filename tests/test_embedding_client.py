"""Embedding 客户端（#106）：OpenAI 兼容 `/embeddings` 的请求形状、排序与失败归类。"""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from app.services.cloud_http import (
    REASON_AUTH,
    REASON_BAD_RESPONSE,
    REASON_HTTP_ERROR,
    REASON_REJECTED,
    REASON_TIMEOUT,
    REASON_UNREACHABLE,
)
from app.services.rag_embedding import (
    EmbeddingClient,
    EmbeddingUnavailable,
)


def _handler(
    requests: list[dict[str, Any]],
    *,
    response_factory: Any = None,
) -> httpx.MockTransport:
    def handle(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        requests.append(
            {
                "url": str(request.url),
                "authorization": request.headers.get("authorization"),
                "body": body,
            }
        )
        if response_factory is not None:
            return response_factory(body)
        inputs = body["input"]
        # 故意倒序返回，消费方必须按 index 排序而不是相信数组顺序。
        data = [
            {"index": index, "embedding": [float(index), float(len(text))]}
            for index, text in enumerate(inputs)
        ]
        return httpx.Response(200, json={"data": list(reversed(data))})

    return httpx.MockTransport(handle)


def test_embed_chunks_requests_and_sorts_results_by_index() -> None:
    requests: list[dict[str, Any]] = []
    client = EmbeddingClient(
        base_url="http://embed.test/v1/",
        key="test-key",
        model="text-embedding-v4",
        timeout_s=5.0,
        transport=_handler(requests),
        batch_size=2,
    )

    vectors = client.embed(["aa", "bbb", "cccc"])

    assert vectors == [[0.0, 2.0], [1.0, 3.0], [0.0, 4.0]]
    assert len(requests) == 2
    assert [request["url"] for request in requests] == [
        "http://embed.test/v1/embeddings",
        "http://embed.test/v1/embeddings",
    ]
    assert [request["authorization"] for request in requests] == [
        "Bearer test-key",
        "Bearer test-key",
    ]
    assert [request["body"]["model"] for request in requests] == [
        "text-embedding-v4",
        "text-embedding-v4",
    ]
    assert [request["body"]["input"] for request in requests] == [
        ["aa", "bbb"],
        ["cccc"],
    ]


def test_embed_empty_input_makes_no_request() -> None:
    requests: list[dict[str, Any]] = []
    client = EmbeddingClient(
        base_url="http://embed.test/v1",
        key="test-key",
        model="text-embedding-v4",
        timeout_s=5.0,
        transport=_handler(requests),
    )

    assert client.embed([]) == []
    assert requests == []


def test_embed_query_returns_one_vector() -> None:
    requests: list[dict[str, Any]] = []
    client = EmbeddingClient(
        base_url="http://embed.test/v1",
        key="test-key",
        model="text-embedding-v4",
        timeout_s=5.0,
        transport=_handler(requests),
    )

    assert client.embed_query("query") == [0.0, 5.0]
    assert requests[0]["body"]["input"] == ["query"]


def test_embed_maps_timeout_and_transport_errors() -> None:
    def timeout(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    def unreachable(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route", request=request)

    timeout_client = EmbeddingClient(
        base_url="http://embed.test/v1",
        key="test-key",
        model="text-embedding-v4",
        timeout_s=5.0,
        transport=httpx.MockTransport(timeout),
    )
    unreachable_client = EmbeddingClient(
        base_url="http://embed.test/v1",
        key="test-key",
        model="text-embedding-v4",
        timeout_s=5.0,
        transport=httpx.MockTransport(unreachable),
    )

    with pytest.raises(EmbeddingUnavailable) as timeout_error:
        timeout_client.embed(["x"])
    assert timeout_error.value.reason == REASON_TIMEOUT

    with pytest.raises(EmbeddingUnavailable) as unreachable_error:
        unreachable_client.embed(["x"])
    assert unreachable_error.value.reason == REASON_UNREACHABLE


@pytest.mark.parametrize(
    ("status", "content", "reason"),
    [
        (500, {"error": {"message": "boom"}}, REASON_HTTP_ERROR),
        (401, {"error": {"message": "bad key"}}, REASON_AUTH),
        (
            400,
            {"error": {"code": "data_inspection_failed", "message": "blocked"}},
            REASON_REJECTED,
        ),
    ],
)
def test_embed_maps_http_failures(
    status: int, content: dict[str, Any], reason: str
) -> None:
    client = EmbeddingClient(
        base_url="http://embed.test/v1",
        key="test-key",
        model="text-embedding-v4",
        timeout_s=5.0,
        transport=_handler([], response_factory=lambda _: httpx.Response(status, json=content)),
    )

    with pytest.raises(EmbeddingUnavailable) as error:
        client.embed(["x"])
    assert error.value.reason == reason


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"data": []},
        {"data": [{"index": 1, "embedding": [1.0]}]},
        {"data": [{"index": 0, "embedding": []}]},
        {"data": [{"index": 0, "embedding": "not-a-list"}]},
        {"data": [{"index": 0, "embedding": [1.0, "x"]}]},
        {
            "data": [
                {"index": 0, "embedding": [1.0]},
                {"index": 1, "embedding": [1.0, 2.0]},
            ]
        },
    ],
)
def test_embed_rejects_broken_responses(body: dict[str, Any]) -> None:
    client = EmbeddingClient(
        base_url="http://embed.test/v1",
        key="test-key",
        model="text-embedding-v4",
        timeout_s=5.0,
        transport=_handler([], response_factory=lambda _: httpx.Response(200, json=body)),
    )

    with pytest.raises(EmbeddingUnavailable) as error:
        client.embed(["a", "b"] if len(body.get("data", [])) == 2 else ["a"])
    assert error.value.reason == REASON_BAD_RESPONSE

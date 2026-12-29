"""可编排的云端 LLM 假服务（真实 HTTP，与 `tests/fake_comfy.py` 同构）。

后端只跟 OpenAI 兼容的 `POST /chat/completions` 打交道（`app/services/llm.py`），
所以这里起一个真的 uvicorn 线程实现那一条路径就够了：

- 正常：返回 `{"positive": ..., "negative": ...}` 的助手文本（正向原样带上用户描述，
  这样"改写产物真的进了工作流"能被单独断言）；
- `timeout`：拖到客户端超时；
- `refusal`：平台审核拦截（`400 data_inspection_failed`）；
- `garbage`：模型回了段不可解析的文字（拒答的另一种形态）；
- `http_500`：服务端错误。

剧本通过 `server.fake.reset("timeout")` 编排，按调用顺序逐次消费。
同时记录每次请求的 `system` / `user`，所以"选的是哪套模板"也能当外部行为断言。
"""

from __future__ import annotations

import asyncio
import threading
from collections import deque
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from tests.fake_server import FakeHttpServer

SUCCESS = "success"
TIMEOUT = "timeout"
REFUSAL = "refusal"
GARBAGE = "garbage"
HTTP_500 = "http_500"
SCENARIOS = (SUCCESS, TIMEOUT, REFUSAL, GARBAGE, HTTP_500)

#: 假模型给的负向词：故意跟四套模板的负向基座都不重合，好区分"谁写的"。
FAKE_NEGATIVE = "ugly, bad anatomy"

#: 平台审核拦截的错误码（千问 MaaS 对违规请求的 400）。
INSPECTION_FAILED = "data_inspection_failed"


class FakeLlm:
    """假 LLM 的状态与剧本；真正的 HTTP 路由在 `build_app()` 里。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._scenarios: deque[str] = deque()
        self.default_scenario = SUCCESS
        self._requests: list[dict[str, Any]] = []
        self._embedding_requests: list[dict[str, Any]] = []
        #: `timeout` 剧本挂起的秒数；客户端超时应当比它短。
        self.timeout_s = 2.0

    # ---- 测试侧控制 -------------------------------------------------------
    def reset(self, *scenarios: str) -> None:
        for scenario in scenarios:
            if scenario not in SCENARIOS:
                raise ValueError(f"未知剧本 {scenario!r}，可选：{', '.join(SCENARIOS)}")
        with self._lock:
            self._scenarios = deque(scenarios)
            self._requests.clear()
            self._embedding_requests.clear()

    @property
    def requests(self) -> list[dict[str, Any]]:
        with self._lock:
            return list(self._requests)

    def systems(self) -> list[str]:
        """每次调用收到的 system 提示词（判断用的是哪套类型模板）。"""

        return [message_content(request, "system") for request in self.requests]

    def users(self) -> list[str]:
        return [message_content(request, "user") for request in self.requests]

    @property
    def embedding_requests(self) -> list[dict[str, Any]]:
        with self._lock:
            return list(self._embedding_requests)

    # ---- 服务侧内部 -------------------------------------------------------
    def _next_scenario(self) -> str:
        with self._lock:
            return self._scenarios.popleft() if self._scenarios else self.default_scenario

    def _record(self, body: Any) -> None:
        with self._lock:
            self._requests.append(body if isinstance(body, dict) else {})

    def _record_embedding(self, body: Any) -> None:
        with self._lock:
            self._embedding_requests.append(body if isinstance(body, dict) else {})

    def build_app(self) -> FastAPI:
        app = FastAPI(title="FakeLLM")
        fake = self

        @app.post("/chat/completions")
        async def chat_completions(request: Request) -> JSONResponse:
            body = await request.json()
            fake._record(body)
            scenario = fake._next_scenario()
            if scenario == TIMEOUT:
                await asyncio.sleep(fake.timeout_s)
                scenario = SUCCESS
            if scenario == HTTP_500:
                return JSONResponse(status_code=500, content={"error": {"message": "boom"}})
            if scenario == REFUSAL:
                return JSONResponse(
                    status_code=400,
                    content={
                        "error": {
                            "code": INSPECTION_FAILED,
                            "message": "data inspection failed",
                        }
                    },
                )
            content = _garbage_text() if scenario == GARBAGE else _answer(body)
            return JSONResponse(
                status_code=200,
                content={
                    "choices": [{"message": {"role": "assistant", "content": content}}],
                },
            )

        @app.post("/embeddings")
        async def embeddings(request: Request) -> JSONResponse:
            """假 embedding：按关键词映射成 3 维方向，供 #106 检索层测试使用。"""

            body: Any = await request.json()
            if not isinstance(body, dict):
                return JSONResponse(
                    status_code=400, content={"error": {"message": "bad body"}}
                )
            fake._record_embedding(body)
            inputs = body.get("input")
            if isinstance(inputs, str):
                inputs = [inputs]
            if not isinstance(inputs, list):
                return JSONResponse(
                    status_code=400, content={"error": {"message": "bad input"}}
                )
            return JSONResponse(
                status_code=200,
                content={
                    "data": [
                        {
                            "object": "embedding",
                            "index": index,
                            "embedding": fake_embedding(str(text)),
                        }
                        for index, text in enumerate(inputs)
                    ]
                },
            )

        return app


class FakeLlmServer(FakeHttpServer):
    """在后台线程里跑 uvicorn；`with FakeLlmServer() as server:` 即可用。"""

    label = "假 LLM"

    def __init__(self) -> None:
        self.fake = FakeLlm()
        super().__init__(self.fake.build_app())


def message_content(body: dict[str, Any], role: str) -> str:
    messages = body.get("messages")
    if not isinstance(messages, list):
        return ""
    for message in messages:
        if isinstance(message, dict) and message.get("role") == role:
            content = message.get("content")
            return content if isinstance(content, str) else ""
    return ""


def _answer(body: dict[str, Any]) -> str:
    """正常剧本：把用户那段描述原样放进 positive（单行化），负向词固定。"""

    user = " ".join(message_content(body, "user").split())
    return (
        '{"positive": "'
        + user.replace('"', "'")
        + '", "negative": "'
        + FAKE_NEGATIVE
        + '"}'
    )


def _garbage_text() -> str:
    """模型拒答的另一种形态：回一段人话，里面没有可解析的 JSON。"""

    return "抱歉，这个描述我没法改写成提示词。"


_EMBEDDING_DIRECTIONS: dict[str, tuple[float, float, float]] = {
    "cat": (1.0, 0.0, 0.0),
    "猫": (1.0, 0.0, 0.0),
    "kitten": (1.0, 0.0, 0.0),
    "dog": (0.0, 1.0, 0.0),
    "狗": (0.0, 1.0, 0.0),
    "puppy": (0.0, 1.0, 0.0),
    "style": (0.0, 0.0, 1.0),
    "画风": (0.0, 0.0, 1.0),
}


def fake_embedding(text: str) -> list[float]:
    """确定性假 embedding：同方向的关键词（cat / 猫 / kitten）语义相近。"""

    lowered = text.lower()
    vector = [0.0, 0.0, 0.0]
    for keyword, direction in _EMBEDDING_DIRECTIONS.items():
        if keyword in lowered:
            for index, delta in enumerate(direction):
                vector[index] += delta
    if vector == [0.0, 0.0, 0.0]:
        return [0.01, 0.01, 0.01]
    return vector

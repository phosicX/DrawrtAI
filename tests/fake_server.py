"""假 HTTP 服务的公共骨架：在后台线程里起一个真的 uvicorn，只绑回环地址（ADR-0003）。

`tests/fake_comfy.py`（假 ComfyUI）与 `tests/fake_llm.py`（假云端 LLM）都用它。抽出来是因为
"绑一个临时端口 → 起线程 → 等 server.started → 收尾" 这二十几行一旦抄两份，迟早会各自漂移
（一个加了 liveness 检查、另一个没加，测试就会偶发挂住而不是报错）。
"""

from __future__ import annotations

import socket
import threading
import time
from typing import Any, Self

import uvicorn


class FakeHttpServer:
    """在后台线程里跑 uvicorn；`with Subclass() as server:` 拿到 `base_url`。"""

    #: 报错文案里用的名字（子类覆盖成"假 ComfyUI" / "假云端 LLM"）。
    label = "假服务"

    def __init__(self, app: Any, *, lifespan: str = "off") -> None:
        self._app = app
        self._lifespan = lifespan
        self._server: uvicorn.Server | None = None
        self._thread: threading.Thread | None = None
        self._port: int | None = None

    @property
    def base_url(self) -> str:
        if self._port is None:
            raise RuntimeError(f"{self.label} 还没启动")
        return f"http://127.0.0.1:{self._port}"

    def __enter__(self) -> Self:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("127.0.0.1", 0))
        self._port = int(sock.getsockname()[1])

        config = uvicorn.Config(
            self._app, log_level="error", access_log=False, lifespan=self._lifespan
        )
        server = uvicorn.Server(config)
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()

        deadline = time.monotonic() + 10
        while not server.started:
            if time.monotonic() > deadline:
                raise RuntimeError(f"{self.label} 没能在 10s 内启动")
            if not thread.is_alive():
                raise RuntimeError(f"{self.label} 线程已退出，端口可能被占用")
            time.sleep(0.01)

        self._server = server
        self._thread = thread
        return self

    def __exit__(self, *exc_info: object) -> None:
        if self._server is not None:
            self._server.should_exit = True
        if self._thread is not None:
            self._thread.join(timeout=10)
        self._server = None
        self._thread = None

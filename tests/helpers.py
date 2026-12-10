"""测试共用的小工具：轮询任务到终态、等某个条件成立、断言静态模块的 MIME。"""

from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

TERMINAL = {"completed", "failed", "blocked"}


def sqlite_database_url(directory: Path, *, filename: str = "drawrtai-test.sqlite3") -> str:
    """测试库 URL：`directory` 下的 SQLite **文件**库（ADR-0006 §1，内存库跨线程不可用）。"""

    return f"sqlite+pysqlite:///{(directory / filename).as_posix()}"

# RFC 9239 推荐 `text/javascript`；`application/javascript` 是历史遗留值，浏览器同样接受。
# Starlette 的 FileResponse 用 `mimetypes.guess_type()` 决定 MIME，而它**在 Windows 上读注册表**，
# 于是同一份静态文件在 Linux/CI 上是前者、在某些 Windows 机器上是后者（#26）。
JS_MIME_TYPES = frozenset({"text/javascript", "application/javascript"})


def assert_javascript_content_type(content_type: str, *, label: str = "") -> None:
    """断言一个响应头是**合法的 JS MIME**——两种合法值之一，不是"任意 content-type"。

    #26 的教训：写死 `text/javascript` 会在 Windows 上必红，而 CI 在 Linux 上永远看不见。
    放宽成"任意"又会放走 `text/plain`（浏览器把它当纯文本，页面静默报废），所以这里只认白名单。
    """

    bare = content_type.split(";")[0].strip().lower()
    assert bare in JS_MIME_TYPES, (
        f"{label or 'JS 模块'}的 content-type 是 {content_type!r}，不是合法的 JS MIME"
    )


def wait_for_terminal(
    client: TestClient, task_id: str, timeout: float = 15.0
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        response = client.get(f"/api/tasks/{task_id}")
        assert response.status_code == 200, response.text
        payload = response.json()
        if payload["status"] in TERMINAL:
            return payload
        time.sleep(0.02)
    raise AssertionError(f"任务 {task_id} 在 {timeout}s 内没有结束")


def wait_until(probe: Callable[[], bool], timeout: float = 10.0) -> None:
    """轮询到条件成立为止；超时抛断言（而不是静默继续，免得后面的断言更难读）。"""

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if probe():
            return
        time.sleep(0.01)
    raise AssertionError("条件在超时前没有成立")
"""测试共用的小工具：轮询任务到终态、等某个条件成立。"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

from fastapi.testclient import TestClient

TERMINAL = {"completed", "failed", "blocked"}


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
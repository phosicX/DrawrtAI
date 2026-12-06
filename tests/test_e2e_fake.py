"""用假服务跑通「提交 → 轮询 → 取图」，全程不碰真机。"""

from __future__ import annotations

import time
from dataclasses import replace
from typing import Any

from fastapi.testclient import TestClient

from app.core.config import Settings
from app.main import create_app
from tests.fake_comfy import HTTP_500, SUCCESS, TIMEOUT, VERDICT_MISSING, FakeComfyServer

TERMINAL = {"completed", "failed", "blocked"}


def _wait_for_terminal(client: TestClient, task_id: str, timeout: float = 15.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        response = client.get(f"/api/tasks/{task_id}")
        assert response.status_code == 200, response.text
        payload = response.json()
        if payload["status"] in TERMINAL:
            return payload
        time.sleep(0.02)
    raise AssertionError(f"任务 {task_id} 在 {timeout}s 内没有结束")


def _submit(client: TestClient, **payload: Any) -> dict[str, Any]:
    body: dict[str, Any] = {"prompt": "a cat reading a book in a library"}
    body.update(payload)
    response = client.post("/api/generate", json=body)
    assert response.status_code == 202, response.text
    submitted = response.json()
    # worker 可能已经抢到任务，提交响应的状态是"当前状态"而不是快照。
    assert submitted["status"] in {"queued", "generating"}, submitted
    assert submitted["task_id"]
    assert submitted["queue_position"] == 0
    return submitted


def test_submit_poll_and_fetch_image(client: TestClient, fake_comfy: FakeComfyServer) -> None:
    fake_comfy.fake.reset(SUCCESS)
    submitted = _submit(client)
    task = _wait_for_terminal(client, submitted["task_id"])

    assert task["status"] == "completed"
    assert task["error"] is None
    assert len(task["images"]) == 1

    image = client.get(task["images"][0]["url"])
    assert image.status_code == 200
    assert image.headers["content-type"] == "image/png"
    assert image.content.startswith(b"\x89PNG")

    download = client.get(task["images"][0]["download_url"])
    assert download.status_code == 200
    assert "attachment" in download.headers["content-disposition"]

    # 假服务收到的正是这次请求：提示词进到了模板，filename_prefix 带任务号。
    sent = fake_comfy.fake.requests
    assert len(sent) == 1
    workflow = sent[0]["prompt"]
    texts = [
        node["inputs"].get("text")
        for node in workflow.values()
        if node.get("class_type") == "CLIPTextEncode"
    ]
    assert "a cat reading a book in a library" in texts
    prefixes = [
        node["inputs"].get("filename_prefix")
        for node in workflow.values()
        if str(node.get("class_type", "")).startswith("SaveImage")
    ]
    assert prefixes == [f"drawrtai_{submitted['task_id']}"]


def test_count_uses_one_batch_call(client: TestClient, fake_comfy: FakeComfyServer) -> None:
    fake_comfy.fake.reset(SUCCESS)
    submitted = _submit(client, count=3)
    task = _wait_for_terminal(client, submitted["task_id"])

    assert task["status"] == "completed"
    assert [image["index"] for image in task["images"]] == [0, 1, 2]
    assert len(fake_comfy.fake.requests) == 1


def test_comfy_5xx_fails_the_task_with_comfy_down(
    client: TestClient, fake_comfy: FakeComfyServer
) -> None:
    fake_comfy.fake.reset(HTTP_500)
    submitted = _submit(client, prompt="anything benign")
    task = _wait_for_terminal(client, submitted["task_id"])

    assert task["status"] == "failed"
    assert task["error"]["code"] == "E_COMFY_DOWN"
    assert client.get("/api/errors").status_code == 200


def test_comfy_timeout_fails_the_task(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    fast_timeout = replace(settings, comfy_poll_timeout_s=0.2, poll_interval_s=0.02)
    with TestClient(create_app(fast_timeout)) as client:
        fake_comfy.fake.reset(TIMEOUT)
        submitted = _submit(client, prompt="slow one")
        task = _wait_for_terminal(client, submitted["task_id"])

    assert task["status"] == "failed"
    assert task["error"]["code"] == "E_COMFY_DOWN"


def test_invalid_payload_is_a_bad_request(client: TestClient) -> None:
    response = client.post("/api/generate", json={"prompt": ""})
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "E_BAD_REQUEST"

    unknown_field = client.post("/api/generate", json={"prompt": "x", "surprise": 1})
    assert unknown_field.status_code == 400
    assert unknown_field.json()["error"]["code"] == "E_BAD_REQUEST"


def test_unknown_task_and_image_are_bad_requests(client: TestClient) -> None:
    missing_task = client.get("/api/tasks/does-not-exist")
    assert missing_task.status_code == 400
    assert missing_task.json()["error"]["code"] == "E_BAD_REQUEST"

    submitted = _submit(client)
    _wait_for_terminal(client, submitted["task_id"])
    missing_image = client.get(f"/api/tasks/{submitted['task_id']}/images/9")
    assert missing_image.status_code == 400
    assert missing_image.json()["error"]["code"] == "E_BAD_REQUEST"


def test_queue_overview_returns_to_idle(client: TestClient, fake_comfy: FakeComfyServer) -> None:
    fake_comfy.fake.reset(SUCCESS)
    submitted = _submit(client)
    _wait_for_terminal(client, submitted["task_id"])

    queue = client.get("/api/queue")
    assert queue.status_code == 200
    assert queue.json() == {"waiting": 0, "running": False}


def test_blocked_image_is_never_deliverable(
    client: TestClient, fake_comfy: FakeComfyServer
) -> None:
    """§6：命中审核的图不给下载地址，展示与下载两个入口都拒绝。

    T1 的 L2 还没接（blocked 恒 False），所以这里直接把已完成任务的图标记为 blocked，
    先把这个安全契约钉死；#2 接上判定后应改成通过假服务的 hit 剧本来构造。
    """

    fake_comfy.fake.reset(SUCCESS)
    submitted = _submit(client)
    task = _wait_for_terminal(client, submitted["task_id"])
    image = task["images"][0]

    stored = client.app.state.runtime.tasks.get(submitted["task_id"])
    assert stored is not None and stored.images
    stored.images[0].blocked = True

    listed = client.get(f"/api/tasks/{submitted['task_id']}").json()
    assert listed["images"][0]["blocked"] is True
    assert listed["images"][0]["download_url"] is None

    display = client.get(image["url"])
    assert display.status_code == 422
    assert display.json()["error"]["code"] == "E_BLOCKED_IMG"

    download = client.get(image["download_url"])
    assert download.status_code == 422
    assert download.json()["error"]["code"] == "E_BLOCKED_IMG"


def test_verdict_missing_completes_until_l2_lands(
    client: TestClient, fake_comfy: FakeComfyServer
) -> None:
    """T1 不消费 nudenet_verdict（L2 属 #2）；#2 接入后这条应改成 E_REVIEW_DOWN。"""

    fake_comfy.fake.reset(VERDICT_MISSING)
    submitted = _submit(client)
    task = _wait_for_terminal(client, submitted["task_id"])
    assert task["status"] == "completed"
    assert task["error"] is None


def test_health_uses_the_same_fake_service(client: TestClient) -> None:
    health = client.get("/api/health").json()
    assert health["comfy"]["reachable"] is True
"""#8 队列语义：串行执行、排队位置、上限拒绝、预计等待。

这些用例共用 `fake.hold()`：按住假服务的 `/history`，就能精确造出「一个在跑、若干个在等」，
不必靠 sleep 碰运气；`release()` 之后任务按 FIFO 依次完成。唯一的例外是"估算跑穿"那两条，
它们必须真的让时间走过去（`time.sleep`），见各自的 docstring。
"""

from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from typing import Any

from fastapi.testclient import TestClient

from app.core.config import Settings
from app.main import create_app
from tests.fake_comfy import FakeComfyServer
from tests.helpers import wait_for_terminal, wait_until


def _submit_id(client: TestClient, **payload: Any) -> str:
    """提交并返回任务号（与 test_e2e_fake 的 `_submit` 不同，那个返回整个响应体）。"""

    body: dict[str, Any] = {"prompt": "a cat reading a book in a library"}
    body.update(payload)
    response = client.post("/api/generate", json=body)
    assert response.status_code == 202, response.text
    return str(response.json()["task_id"])


def _task(client: TestClient, task_id: str) -> dict[str, Any]:
    response = client.get(f"/api/tasks/{task_id}")
    assert response.status_code == 200, response.text
    return response.json()


def test_queue_full_is_rejected_with_e_queue_full(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """AC：队列达到上限时立刻 429 `E_QUEUE_FULL`，而不是让用户无限等。"""

    small = replace(settings, queue_max=2)
    fake_comfy.fake.hold()
    with TestClient(create_app(small)) as client:
        try:
            running = _submit_id(client)
            wait_until(lambda: _task(client, running)["status"] == "generating")
            waiting = [_submit_id(client), _submit_id(client)]  # 排队 2 个 == QUEUE_MAX
            rejected = client.post("/api/generate", json={"prompt": "one more cat"})
        finally:
            fake_comfy.fake.release()

        assert rejected.status_code == 429
        assert rejected.json()["error"]["code"] == "E_QUEUE_FULL"

        # 上限只拦"此刻排不下"的提交，不是永久黑名单：队列清空后重新接受。
        for task_id in [running, *waiting]:
            wait_for_terminal(client, task_id)
        accepted = client.post("/api/generate", json={"prompt": "a quiet lake at dawn"})
        assert accepted.status_code == 202, accepted.text


def test_queue_position_moves_up_when_the_task_ahead_finishes(
    client: TestClient, fake_comfy: FakeComfyServer
) -> None:
    """AC：一个任务完成后，后面任务的排队位置整体前移。"""

    fake_comfy.fake.hold()
    try:
        first = _submit_id(client)
        second = _submit_id(client)
        third = _submit_id(client)
        wait_until(lambda: _task(client, first)["status"] == "generating")

        # 正在生成的那张不算"前方"：第二张就是队首，第三张前面只有第二张。
        assert _task(client, second)["queue_position"] == 0
        assert _task(client, third)["queue_position"] == 1
    finally:
        fake_comfy.fake.release()

    def third_moved_up() -> bool:
        payload = _task(client, third)
        return payload["status"] == "queued" and payload["queue_position"] == 0

    # 必须在前移的**那一刻**看到：终态的位置同样是 0，只看最终值证明不了"前移"。
    wait_until(third_moved_up)
    for task_id in (first, second, third):
        wait_for_terminal(client, task_id)

    assert _task(client, first)["status"] == "completed"
    assert _task(client, second)["queue_position"] == 0


def test_concurrent_submissions_never_run_two_tasks_at_once(
    client: TestClient, fake_comfy: FakeComfyServer
) -> None:
    """AC：并发提交时同一时刻只有一个任务处于生成态。

    判据取自**假服务**而不是逐任务轮询：三次 `GET /api/tasks` 是三个不同瞬间的采样，
    任务 A 完成、B 开始的那一刻，采样会把两边拼成"两个都在生成"的假象。
    假服务看到的是真相：串行 worker 必须先取走 A 的结果，才会提交 B。
    """

    fake_comfy.fake.hold()
    barrier = threading.Barrier(3)

    def submit_at_once(_: int) -> str:
        barrier.wait(timeout=10)  # 三个 POST 同一瞬间发出，才叫"并发提交"
        return _submit_id(client)

    try:
        with ThreadPoolExecutor(max_workers=3) as pool:
            ids = list(pool.map(submit_at_once, range(3)))

        # worker 先把状态置成 generating、再 POST /prompt：要等假服务真的看到那张 prompt 才稳定。
        wait_until(lambda: fake_comfy.fake.max_in_flight == 1)
        # 闸门按住时如果 worker 不是串行的，三张会同时处于 generating。
        statuses = [_task(client, task_id)["status"] for task_id in ids]
        assert statuses.count("generating") == 1, statuses
        assert statuses.count("queued") == 2, statuses
    finally:
        fake_comfy.fake.release()

    for task_id in ids:
        wait_for_terminal(client, task_id)
    assert [_task(client, task_id)["status"] for task_id in ids] == ["completed"] * 3
    # 全程没有任何一次"上一张还没出结果就提交下一张"。
    assert fake_comfy.fake.max_in_flight == 1


def test_submit_response_carries_position_and_estimate(
    client: TestClient, fake_comfy: FakeComfyServer
) -> None:
    """AC：提交那一刻就能显示"前方 N 个任务（约 M 秒）"，不用等第一次轮询。"""

    fake_comfy.fake.hold()
    try:
        first = client.post("/api/generate", json={"prompt": "first cat"})
        assert first.status_code == 202
        wait_until(lambda: _task(client, first.json()["task_id"])["status"] == "generating")
        second = client.post("/api/generate", json={"prompt": "second cat"})
    finally:
        fake_comfy.fake.release()

    assert second.status_code == 202
    payload = second.json()
    assert payload["queue_position"] == 0  # 正在生成的那张不算"前方"
    assert 0 <= payload["estimated_wait_s"] <= 15


def test_estimated_wait_covers_the_running_task_and_the_queue(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """等待秒数是"还要等多久"：排队时算到轮到自己，生成中算到出图，终态是 0。"""

    fast = replace(settings, wait_per_image_s=10)
    fake_comfy.fake.hold()
    with TestClient(create_app(fast)) as client:
        try:
            first = _submit_id(client, count=1)
            wait_until(lambda: _task(client, first)["status"] == "generating")
            second = _submit_id(client, count=1)
            third = _submit_id(client, count=3)

            first_task = _task(client, first)
            second_task = _task(client, second)
            third_task = _task(client, third)
        finally:
            fake_comfy.fake.release()

        # 生成中：这张图预计还要多久。
        assert first_task["queue_position"] == 0
        assert 0 <= first_task["estimated_wait_s"] <= 10
        # 排队中：正在生成那张的剩余（≈10s）就是我的等待；自己出几张图不影响"开始生成"的时间。
        assert second_task["queue_position"] == 0
        assert 0 <= second_task["estimated_wait_s"] <= 10
        # 前面有生成中的 1 张 + 排队的 1 张（1 张图 ≈ 10s）。
        assert third_task["queue_position"] == 1
        assert third_task["estimated_wait_s"] >= second_task["estimated_wait_s"] + 9
        assert third_task["estimated_wait_s"] <= 30

        for task_id in (first, second, third):
            wait_for_terminal(client, task_id)
        assert _task(client, first)["estimated_wait_s"] == 0


def test_estimate_counts_the_running_tasks_images(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """AC（#9）：等待秒数把前方的图数算进去，而不是只按任务数算。

    前面跑着一份 3 张的批次，后面的人要等的是「3 张出完」，不是「1 个任务出完」。
    """

    fast = replace(settings, wait_per_image_s=10)
    fake_comfy.fake.hold()
    with TestClient(create_app(fast)) as client:
        try:
            running = _submit_id(client, count=3)
            wait_until(lambda: _task(client, running)["status"] == "generating")
            running_wait = _task(client, running)["estimated_wait_s"]
            queued = _submit_id(client, count=1)
            payload = _task(client, queued)
        finally:
            fake_comfy.fake.release()

        # 正在生成的不占"前方"名额，但占时间：排在后面就是等它把 3 张出完。
        assert payload["queue_position"] == 0
        # 单张的估算只有 10s；排队的等待超过它，说明前方的图数确实被算进去了。
        assert running_wait > 10
        assert payload["estimated_wait_s"] > 10
        assert payload["estimated_wait_s"] <= running_wait

        for task_id in (running, queued):
            wait_for_terminal(client, task_id)


def test_overrunning_generation_reports_zero_and_never_negative(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """估算被跑穿（冷启动常见）时给 0 而不是负数；页面据此不报"约 0 秒"。"""

    fast = replace(settings, wait_per_image_s=1)
    fake_comfy.fake.hold()
    with TestClient(create_app(fast)) as client:
        try:
            task_id = _submit_id(client, count=1)
            wait_until(lambda: _task(client, task_id)["status"] == "generating")
            time.sleep(1.1)  # 1 张 ≈ 1s，已经跑穿
            payload = _task(client, task_id)
        finally:
            fake_comfy.fake.release()

        assert payload["status"] == "generating"
        assert payload["estimated_wait_s"] == 0


def test_queued_task_behind_an_overrun_gets_zero_and_no_fake_seconds(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """交叉审 blocker 1：前一张跑穿时，排队任务也拿到 0。

    那时"还要等多久"确实不知道（估算已经用尽），编一个 0 秒会让页面说"马上轮到"。
    服务端如实给 0，页面把 0 的秒数整个收起来（见 static/js/queue.js 与它的 node 用例）。
    """

    fast = replace(settings, wait_per_image_s=1)
    fake_comfy.fake.hold()
    with TestClient(create_app(fast)) as client:
        try:
            running = _submit_id(client, count=1)
            wait_until(lambda: _task(client, running)["status"] == "generating")
            time.sleep(1.1)  # 让它跑穿
            queued = _submit_id(client, count=1)
            payload = _task(client, queued)
        finally:
            fake_comfy.fake.release()

        assert payload["status"] == "queued"
        assert payload["queue_position"] == 0
        assert payload["estimated_wait_s"] == 0
"""假服务自身的六种剧本必须真的按剧本走（T2 起会拿它断言审核分支）。"""

from __future__ import annotations

import json
from typing import Any

import httpx

from tests.fake_comfy import (
    HIT,
    HIT_PARTIAL,
    HTTP_500,
    SUCCESS,
    TIMEOUT,
    VERDICT_MISSING,
    FakeComfyServer,
)


def _workflow(batch_size: int = 1) -> dict[str, Any]:
    """最小的出图工作流：真机只会为**跑过的节点**写 outputs，所以审核 / 保存节点也要在里面。

    超分模板没有 `ApplyNudenet`（#72）——假服务因此对那种执行不产出判定字段，见 fake_comfy.py。
    """

    return {
        "5": {"class_type": "EmptyLatentImage", "inputs": {"batch_size": batch_size}},
        "9": {"class_type": "ApplyNudenet", "inputs": {}},
        "11": {"class_type": "SaveImageAdvanced", "inputs": {}},
    }


def _submit(server: FakeComfyServer, workflow: dict[str, Any] | None = None) -> str:
    response = httpx.post(
        f"{server.base_url}/prompt",
        json={"prompt": workflow or _workflow(), "client_id": "test"},
        timeout=5,
    )
    assert response.status_code == 200, response.text
    return str(response.json()["prompt_id"])


def _history(server: FakeComfyServer, prompt_id: str) -> dict[str, Any]:
    response = httpx.get(f"{server.base_url}/history/{prompt_id}", timeout=5)
    assert response.status_code == 200
    return response.json()


def test_success_scenario_returns_clean_images(fake_comfy: FakeComfyServer) -> None:
    fake_comfy.fake.reset(SUCCESS)
    prompt_id = _submit(fake_comfy)
    entry = _history(fake_comfy, prompt_id)[prompt_id]

    images = entry["outputs"]["11"]["images"]
    assert len(images) == 1
    verdict = json.loads(entry["outputs"]["9"]["nudenet_verdict"][0])
    assert verdict["blocked"] is False
    assert verdict["image_count"] == 1
    # 真实节点会把没到阈值的低分检出也写进 hits：没命中 ≠ hits 为空。
    assert verdict["images"][0]["hits"][0]["label"] == "FACE_FEMALE"

    image = httpx.get(
        f"{fake_comfy.base_url}/view", params={"filename": images[0]["filename"]}, timeout=5
    )
    assert image.status_code == 200
    assert image.content.startswith(b"\x89PNG")


def test_hit_scenario_returns_blocked_verdict_and_censored_bytes(
    fake_comfy: FakeComfyServer,
) -> None:
    fake_comfy.fake.reset(HIT)
    prompt_id = _submit(fake_comfy)
    entry = _history(fake_comfy, prompt_id)[prompt_id]

    verdict = json.loads(entry["outputs"]["9"]["nudenet_verdict"][0])
    assert verdict["blocked"] is True
    assert verdict["images"][0]["hits"][0]["label"] == "FEMALE_BREAST_EXPOSED"
    assert "censored" in entry["outputs"]["11"]["images"][0]["filename"]

    censored = httpx.get(
        f"{fake_comfy.base_url}/view",
        params={"filename": entry["outputs"]["11"]["images"][0]["filename"]},
        timeout=5,
    )
    assert censored.content != b""


def test_batch_sizes_follow_the_submitted_workflow(fake_comfy: FakeComfyServer) -> None:
    fake_comfy.fake.reset(SUCCESS)
    prompt_id = _submit(fake_comfy, _workflow(batch_size=3))
    entry = _history(fake_comfy, prompt_id)[prompt_id]
    assert len(entry["outputs"]["11"]["images"]) == 3
    verdict = json.loads(entry["outputs"]["9"]["nudenet_verdict"][0])
    assert verdict["image_count"] == 3


def test_hit_partial_scenario_blocks_only_the_second_image(
    fake_comfy: FakeComfyServer,
) -> None:
    fake_comfy.fake.reset(HIT_PARTIAL)
    prompt_id = _submit(fake_comfy, _workflow(batch_size=2))
    entry = _history(fake_comfy, prompt_id)[prompt_id]

    verdict = json.loads(entry["outputs"]["9"]["nudenet_verdict"][0])
    assert verdict["blocked"] is True
    assert [image["blocked"] for image in verdict["images"]] == [False, True]


def test_timeout_scenario_never_completes(fake_comfy: FakeComfyServer) -> None:
    fake_comfy.fake.reset(TIMEOUT)
    prompt_id = _submit(fake_comfy)
    assert _history(fake_comfy, prompt_id) == {}


def test_http_500_scenario_fails_the_submission(fake_comfy: FakeComfyServer) -> None:
    fake_comfy.fake.reset(HTTP_500)
    response = httpx.post(
        f"{fake_comfy.base_url}/prompt", json={"prompt": _workflow()}, timeout=5
    )
    assert response.status_code == 500


def test_verdict_missing_scenario_omits_the_verdict(fake_comfy: FakeComfyServer) -> None:
    fake_comfy.fake.reset(VERDICT_MISSING)
    prompt_id = _submit(fake_comfy)
    outputs = _history(fake_comfy, prompt_id)[prompt_id]["outputs"]
    assert "11" in outputs
    assert all("nudenet_verdict" not in node for node in outputs.values())


def test_history_without_id_lists_completed_prompts(fake_comfy: FakeComfyServer) -> None:
    fake_comfy.fake.reset(HIT, TIMEOUT)
    first = _submit(fake_comfy)
    second = _submit(fake_comfy)

    response = httpx.get(f"{fake_comfy.base_url}/history", timeout=5)
    assert response.status_code == 200
    history = response.json()
    assert list(history) == [first]
    assert history[first]["outputs"]["11"]["images"]
    assert second not in history


def test_scenarios_are_consumed_in_order(fake_comfy: FakeComfyServer) -> None:
    fake_comfy.fake.reset(HIT, SUCCESS)
    first = _submit(fake_comfy)
    second = _submit(fake_comfy)
    first_verdict = json.loads(
        _history(fake_comfy, first)[first]["outputs"]["9"]["nudenet_verdict"][0]
    )
    second_verdict = json.loads(
        _history(fake_comfy, second)[second]["outputs"]["9"]["nudenet_verdict"][0]
    )
    assert first_verdict["blocked"] is True
    assert second_verdict["blocked"] is False
    assert len(fake_comfy.fake.requests) == 2


def test_hold_keeps_every_prompt_unfinished_until_released(
    fake_comfy: FakeComfyServer,
) -> None:
    """#8 的并发用例要靠这个闸门：按住时任务停在"生成中"，队列才会堆起来。"""

    fake_comfy.fake.reset(SUCCESS)
    fake_comfy.fake.hold()
    prompt_id = _submit(fake_comfy)
    assert _history(fake_comfy, prompt_id) == {}

    fake_comfy.fake.release()
    entry = _history(fake_comfy, prompt_id)[prompt_id]
    assert entry["outputs"]["11"]["images"]

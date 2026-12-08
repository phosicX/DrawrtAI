"""#5 高级模式：采样参数、自定义分辨率、种子复现与提交前校验。

全部走 HTTP 接口与假 ComfyUI：断言的是"送去 ComfyUI 的工作流长什么样"，
而不是队列内部的私有结构。非法参数一律在入队前被 `400` 挡住，任务与 ComfyUI 都看不到。
"""

from __future__ import annotations

import copy
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.main import create_app
from app.models.sampling import SAMPLERS, SCHEDULERS
from tests.fake_comfy import SUCCESS, FakeComfyServer
from tests.helpers import wait_for_terminal

MAX_SEED = 2**32 - 1


def _submit(client: TestClient, **payload: Any) -> Any:
    body: dict[str, Any] = {
        "mode": "advanced",
        "prompt": "a cat reading a book in a library",
    }
    body.update(payload)
    return client.post("/api/generate", json=body)


def _only(workflow: dict[str, Any], class_type: str) -> dict[str, Any]:
    nodes = [node for node in workflow.values() if node.get("class_type") == class_type]
    assert len(nodes) == 1, (class_type, nodes)
    return nodes[0]["inputs"]


def _sent_workflows(fake_comfy: FakeComfyServer) -> list[dict[str, Any]]:
    return [request["prompt"] for request in fake_comfy.fake.requests]


def _without_output_prefix(workflow: dict[str, Any]) -> dict[str, Any]:
    """把 `drawrtai_<task_id>` 归一化，否则两次提交的整图永远不相等。"""

    normalized = copy.deepcopy(workflow)
    for node in normalized.values():
        if "filename_prefix" in node.get("inputs", {}):
            node["inputs"]["filename_prefix"] = "<task>"
    return normalized


def _advanced_task(client: TestClient, **payload: Any) -> Any:
    response = _submit(client, **payload)
    assert response.status_code == 202, response.text
    task = wait_for_terminal(client, response.json()["task_id"])
    assert task["status"] == "completed", task
    return task


def test_advanced_params_override_the_manifest_defaults(
    client: TestClient, fake_comfy: FakeComfyServer
) -> None:
    """AC：用户手填的种子、步数、CFG、采样器、调度器、降噪与尺寸全部进到工作流。"""

    fake_comfy.fake.reset(SUCCESS)
    _advanced_task(
        client,
        model="Anima_base-v1.0",
        width=768,
        height=1024,
        seed=42,
        steps=12,
        cfg=4.5,
        sampler_name="dpmpp_2m",
        scheduler="karras",
        denoise=0.75,
        negative_prompt="lowres, blurry",
    )

    workflow = _sent_workflows(fake_comfy)[0]
    sampler = _only(workflow, "KSampler")
    assert sampler["seed"] == 42
    assert sampler["steps"] == 12
    assert sampler["cfg"] == 4.5
    assert sampler["sampler_name"] == "dpmpp_2m"
    assert sampler["scheduler"] == "karras"
    assert sampler["denoise"] == 0.75

    latent = _only(workflow, "EmptyLatentImage")
    assert (latent["width"], latent["height"]) == (768, 1024)

    texts = [
        node["inputs"].get("text")
        for node in workflow.values()
        if node.get("class_type") == "CLIPTextEncode"
    ]
    # #7：强制负向词固定在前，用户写的那一串原样保留在后半段。
    assert any(text.endswith(", lowres, blurry") for text in texts), texts


def test_same_seed_and_params_send_the_same_comfy_parameters(
    client: TestClient, fake_comfy: FakeComfyServer
) -> None:
    """AC：同模型、同种子、同参数提交两次，送去 ComfyUI 的采样参数逐字段一致。"""

    fake_comfy.fake.reset(SUCCESS)
    params: dict[str, Any] = {
        "model": "Anima_base-v1.0",
        "seed": 7,
        "steps": 30,
        "cfg": 6.5,
        "sampler_name": "dpmpp_2m_sde",
        "scheduler": "karras",
        "denoise": 1.0,
        "width": 1024,
        "height": 1024,
    }
    _advanced_task(client, **params)
    _advanced_task(client, **params)

    first, second = _sent_workflows(fake_comfy)
    # 整张图比对，但每个任务的文件名前缀本来就不同（drawrtai_<task_id>），归一化后再比。
    assert _without_output_prefix(first) == _without_output_prefix(second)


def test_omitted_sampling_params_fall_back_to_the_manifest(
    client: TestClient, fake_comfy: FakeComfyServer
) -> None:
    """高级模式留空的字段用该模型的清单默认值，而不是模板里的残留值。"""

    fake_comfy.fake.reset(SUCCESS)
    _advanced_task(client, model="Counterfeit_v3.0", width=512, height=768)

    sampler = _only(_sent_workflows(fake_comfy)[0], "KSampler")
    assert sampler["steps"] == 25
    assert sampler["cfg"] == 6
    assert sampler["sampler_name"] == "dpmpp_2m"
    assert sampler["scheduler"] == "karras"
    assert sampler["denoise"] == 1
    assert 0 <= sampler["seed"] <= MAX_SEED


def test_empty_seed_is_randomised_per_submission(
    client: TestClient, fake_comfy: FakeComfyServer
) -> None:
    """空 seed 由服务端随机；两次提交不该复用模板里的同一个种子。"""

    fake_comfy.fake.reset(SUCCESS)
    _advanced_task(client)
    _advanced_task(client)
    seeds = [_only(workflow, "KSampler")["seed"] for workflow in _sent_workflows(fake_comfy)]

    assert all(0 <= seed <= MAX_SEED for seed in seeds)
    assert len(set(seeds)) == 2


def test_advanced_custom_resolution_is_not_limited_to_the_whitelist(
    client: TestClient, fake_comfy: FakeComfyServer
) -> None:
    """AC：高级模式自定义分辨率只要求 8 的倍数、边长 ≤1536，不受白名单限制。"""

    fake_comfy.fake.reset(SUCCESS)
    _advanced_task(client, model="Anima_base-v1.0", width=768, height=1024)

    latent = _only(_sent_workflows(fake_comfy)[0], "EmptyLatentImage")
    assert (latent["width"], latent["height"]) == (768, 1024)


def test_normal_mode_still_requires_a_whitelisted_resolution(client: TestClient) -> None:
    """白名单没有被高级模式放宽：普通模式仍只接受清单里列出的尺寸。"""

    response = client.post(
        "/api/generate",
        json={"prompt": "x", "mode": "normal", "width": 768, "height": 1024},
    )

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "E_BAD_REQUEST"


@pytest.mark.parametrize(
    "payload",
    [
        pytest.param({"steps": 0}, id="steps-too-small"),
        pytest.param({"steps": 151}, id="steps-too-large"),
        pytest.param({"cfg": -0.1}, id="cfg-negative"),
        pytest.param({"cfg": 30.1}, id="cfg-too-large"),
        pytest.param({"denoise": 0}, id="denoise-zero"),
        pytest.param({"denoise": 1.5}, id="denoise-too-large"),
        pytest.param({"seed": -1}, id="seed-negative"),
        pytest.param({"seed": MAX_SEED + 1}, id="seed-too-large"),
        pytest.param({"sampler_name": "ddim"}, id="sampler-not-curated"),
        pytest.param({"scheduler": "turbo"}, id="scheduler-not-curated"),
        pytest.param({"width": 1004, "height": 1024}, id="not-multiple-of-8"),
        pytest.param({"width": 1544, "height": 1024}, id="side-too-long"),
        pytest.param({"width": 56, "height": 64}, id="side-too-short"),
        pytest.param({"width": 768}, id="width-without-height"),
        pytest.param({"height": 1024}, id="height-without-width"),
    ],
)
def test_invalid_advanced_params_are_rejected_before_queueing(
    client: TestClient, fake_comfy: FakeComfyServer, payload: dict[str, Any]
) -> None:
    """AC：非法参数组合在提交时被挡住——400、任务不建、ComfyUI 一次都不调。"""

    fake_comfy.fake.reset(SUCCESS)
    response = _submit(client, **payload)

    assert response.status_code == 400, response.text
    assert response.json()["error"]["code"] == "E_BAD_REQUEST"
    assert fake_comfy.fake.requests == []
    assert client.get("/api/queue").json() == {"waiting": 0, "running": False}


@pytest.mark.parametrize(
    "payload",
    [
        pytest.param({"seed": 7}, id="seed"),
        pytest.param({"steps": 20}, id="steps"),
        pytest.param({"cfg": 7}, id="cfg"),
        pytest.param({"sampler_name": "euler"}, id="sampler"),
        pytest.param({"scheduler": "normal"}, id="scheduler"),
        pytest.param({"denoise": 0.9}, id="denoise"),
    ],
)
def test_normal_mode_rejects_advanced_params(
    client: TestClient, payload: dict[str, Any]
) -> None:
    """高级字段（含手填种子）普通模式收到就 400，不静默忽略用户输入。"""

    response = client.post(
        "/api/generate", json={"prompt": "x", "mode": "normal", **payload}
    )

    assert response.status_code == 400, response.text
    assert response.json()["error"]["code"] == "E_BAD_REQUEST"


def test_advanced_positive_prompt_hits_the_local_gate(
    settings: Settings, fake_comfy: FakeComfyServer, tmp_path: Path
) -> None:
    """AC：高级模式多填采样参数也不能把违规词藏进 positive 绕过 L1——422、不建任务、不碰 ComfyUI。"""

    blocklist = tmp_path / "moderation" / "blocklist.txt"
    blocklist.parent.mkdir(parents=True, exist_ok=True)
    blocklist.write_text("sexual\tsyntheticword\n", encoding="utf-8")
    gated = replace(settings, moderation_blocklist_path=blocklist)

    fake_comfy.fake.reset(SUCCESS)
    with TestClient(create_app(gated)) as client:
        positive = _submit(
            client,
            prompt="syntheticword",
            steps=20,
            sampler_name="euler",
        )

    assert positive.status_code == 422, positive.text
    assert positive.json()["error"]["code"] == "E_BLOCKED_TEXT"
    assert fake_comfy.fake.requests == []


def test_advanced_negative_prompt_does_not_hit_the_local_gate(
    settings: Settings, fake_comfy: FakeComfyServer, tmp_path: Path
) -> None:
    """negative 不触发本地闸，见 #27：本地词表只扫 positive，负向词交给云端按正负组合判断。"""

    blocklist = tmp_path / "moderation" / "blocklist.txt"
    blocklist.parent.mkdir(parents=True, exist_ok=True)
    blocklist.write_text("sexual\tsyntheticword\n", encoding="utf-8")
    gated = replace(settings, moderation_blocklist_path=blocklist)

    fake_comfy.fake.reset(SUCCESS)
    with TestClient(create_app(gated)) as client:
        negative = _submit(
            client,
            prompt="a quiet lake",
            negative_prompt="lowres, syntheticword",
            scheduler="karras",
        )
        assert negative.status_code == 202, negative.text
        task = wait_for_terminal(client, negative.json()["task_id"])

    assert task["status"] == "completed", task
    samplers = [_only(workflow, "KSampler") for workflow in _sent_workflows(fake_comfy)]
    assert samplers and samplers[0]["scheduler"] == "karras"


def test_the_published_enums_are_the_eight_and_nine_the_ticket_asks_for() -> None:
    """AC 的"八个精选采样器、九个调度器"是契约数字，不是文案里的约数。"""

    assert len(SAMPLERS) == 8
    assert len(set(SAMPLERS)) == 8
    assert len(SCHEDULERS) == 9
    assert len(set(SCHEDULERS)) == 9
    # 清单里的默认值必须落在精选列表里，否则启动校验会拒绝（见 test_model_catalogue）。
    assert "euler_ancestral" in SAMPLERS
    assert "dpmpp_2m" in SAMPLERS
    assert "normal" in SCHEDULERS
    assert "karras" in SCHEDULERS
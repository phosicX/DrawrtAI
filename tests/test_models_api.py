"""`GET /api/models` 与「提交时绑定模型/分辨率」（#3）。"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.main import create_app
from app.models.sampling import SAMPLERS, SCHEDULERS
from tests.fake_comfy import SUCCESS, FakeComfyServer
from tests.helpers import make_client
from tests.helpers import wait_for_terminal as _wait_for_terminal


def _submit(client: TestClient, **payload: Any) -> dict[str, Any]:
    body: dict[str, Any] = {"prompt": "a cat reading a book in a library"}
    body.update(payload)
    response = client.post("/api/generate", json=body)
    assert response.status_code == 202, response.text
    return response.json()


def _only(workflow: dict[str, Any], class_type: str) -> dict[str, Any]:
    nodes = [node for node in workflow.values() if node.get("class_type") == class_type]
    assert len(nodes) == 1, (class_type, nodes)
    return nodes[0]["inputs"]


def _sent_workflow(fake_comfy: FakeComfyServer) -> dict[str, Any]:
    assert len(fake_comfy.fake.requests) == 1
    workflow: dict[str, Any] = fake_comfy.fake.requests[0]["prompt"]
    return workflow


def test_models_endpoint_describes_the_catalogue(client: TestClient) -> None:
    response = client.get("/api/models")

    assert response.status_code == 200
    body = response.json()
    assert [entry["type"] for entry in body["types"]] == [
        "Anima",
        "Illustrious (IL)",
        "SDXL (XL)",
        "SD1.5 (SD1)",
    ]
    assert sum(len(entry["models"]) for entry in body["types"]) == 6

    anima = body["types"][0]
    assert anima["resolutions"] == [{"width": 1024, "height": 1024}]
    model = anima["models"][0]
    assert model == {
        "name": "Anima_base-v1.0",
        "paint_style": "anim",
        "web_url": "https://civitai.red/models/2458426/anima",
        "defaults": {
            "steps": 25,
            "cfg": 6.0,
            "sampler_name": "euler_ancestral",
            "scheduler": "normal",
            "denoise": 1.0,
        },
    }
    # 内部字段（clip/vae/模板种类）不外泄，前端只需要选择所需的信息。
    assert "clip" not in model
    assert "workflow" not in anima


def test_models_endpoint_exposes_the_advanced_enums(client: TestClient) -> None:
    """#5：高级模式的两个下拉框由接口提供枚举，前端不另抄一份。"""

    body = client.get("/api/models").json()

    assert tuple(body["samplers"]) == SAMPLERS
    assert tuple(body["schedulers"]) == SCHEDULERS
    assert len(body["samplers"]) == 8
    assert len(body["schedulers"]) == 9
    # 清单默认值必须能在下拉框里选中，否则页面会显示一个不存在的值。
    for entry in body["types"]:
        for model in entry["models"]:
            assert model["defaults"]["sampler_name"] in body["samplers"]
            assert model["defaults"]["scheduler"] in body["schedulers"]


def test_submit_unknown_model_is_rejected_before_queueing(settings: Settings) -> None:
    with make_client(settings) as client:
        response = client.post(
            "/api/generate", json={"prompt": "x", "model": "not-in-the-manifest"}
        )

        assert response.status_code == 400
        assert response.json()["error"]["code"] == "E_BAD_REQUEST"
        assert "not-in-the-manifest" in response.json()["error"]["message"]
        assert client.get("/api/queue").json() == {"waiting": 0, "running": False}


@pytest.mark.parametrize(
    "payload",
    [
        pytest.param(
            {"model": "Counterfeit_v3.0", "width": 1024, "height": 1024}, id="xl-size-on-sd1"
        ),
        pytest.param({"width": 1024}, id="width-without-height"),
        pytest.param({"height": 1024}, id="height-without-width"),
        pytest.param({"width": 512, "height": 512}, id="not-in-anima-whitelist"),
    ],
)
def test_submit_size_outside_the_whitelist_is_rejected(
    client: TestClient, payload: dict[str, Any]
) -> None:
    body: dict[str, Any] = {"prompt": "x"}
    body.update(payload)
    response = client.post("/api/generate", json=body)

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "E_BAD_REQUEST"
    assert client.get("/api/queue").json() == {"waiting": 0, "running": False}


def test_submit_defaults_to_first_model_and_first_resolution(
    client: TestClient, fake_comfy: FakeComfyServer
) -> None:
    fake_comfy.fake.reset(SUCCESS)
    submitted = _submit(client)
    _wait_for_terminal(client, submitted["task_id"])

    workflow = _sent_workflow(fake_comfy)
    assert _only(workflow, "CheckpointLoaderSimple")["ckpt_name"] == (
        "Anima_base-v1.0.safetensors"
    )
    assert _only(workflow, "CLIPLoader")["clip_name"] == "anima_baseV10_txt.safetensors"
    assert _only(workflow, "VAELoader")["vae_name"] == "qwenImage_qwenImageVAE.safetensors"
    latent = _only(workflow, "EmptyLatentImage")
    assert (latent["width"], latent["height"]) == (1024, 1024)


def test_submit_named_merge_model_uses_its_checkpoint_and_defaults(
    client: TestClient, fake_comfy: FakeComfyServer
) -> None:
    fake_comfy.fake.reset(SUCCESS)
    submitted = _submit(client, model="JuggernautXL_Ragnarok")
    _wait_for_terminal(client, submitted["task_id"])

    workflow = _sent_workflow(fake_comfy)
    assert _only(workflow, "CheckpointLoaderSimple")["ckpt_name"] == (
        "JuggernautXL_Ragnarok.safetensors"
    )
    sampler = _only(workflow, "KSampler")
    assert sampler["sampler_name"] == "euler_ancestral"
    assert sampler["scheduler"] == "normal"
    assert sampler["steps"] == 25
    assert sampler["cfg"] == 6
    latent = _only(workflow, "EmptyLatentImage")
    assert (latent["width"], latent["height"]) == (1024, 1024)


def test_submit_whitelisted_resolution_overrides_the_default(
    client: TestClient, fake_comfy: FakeComfyServer
) -> None:
    fake_comfy.fake.reset(SUCCESS)
    submitted = _submit(client, model="Counterfeit_v3.0", width=512, height=768)
    _wait_for_terminal(client, submitted["task_id"])

    workflow = _sent_workflow(fake_comfy)
    assert _only(workflow, "CheckpointLoaderSimple")["ckpt_name"] == (
        "Counterfeit_v3.0.safetensors"
    )
    latent = _only(workflow, "EmptyLatentImage")
    assert (latent["width"], latent["height"]) == (512, 768)
    sampler = _only(workflow, "KSampler")
    assert sampler["sampler_name"] == "dpmpp_2m"
    assert sampler["scheduler"] == "karras"


def test_startup_refuses_a_broken_manifest(settings: Settings, tmp_path: Path) -> None:
    path = tmp_path / "model.yaml"
    path.write_text("schema: drawrtai.models/1\ntypes: []\n", encoding="utf-8")
    broken = replace(settings, model_manifest_path=path)

    with pytest.raises(RuntimeError, match="模型清单"), TestClient(create_app(broken)):
        pass


FICTIONAL_MANIFEST = """\
schema: drawrtai.models/1
model_directory: fictional
types:
  - type: Fictional
    prompt_template: anima
    workflow: merge
    resolutions:
      - width: 768
        height: 768
    models:
      - name: Fictional_v9.safetensors
        paint_style: realistic
        web_url: https://example.invalid/fictional
        defaults:
          steps: 12
          cfg: 5.0
          sampler_name: euler
          scheduler: normal
          denoise: 1.0
"""


def test_a_fictional_manifest_entry_is_listed_and_generated(
    settings: Settings, fake_comfy: FakeComfyServer, tmp_path: Path
) -> None:
    """AC：只改清单就能被列出并出图，代码里没有写死的模型名。"""

    fake_comfy.fake.reset(SUCCESS)
    path = tmp_path / "fictional.yaml"
    path.write_text(FICTIONAL_MANIFEST, encoding="utf-8")

    with make_client(replace(settings, model_manifest_path=path)) as client:
        listing = client.get("/api/models").json()["types"]
        assert [entry["type"] for entry in listing] == ["Fictional"]
        assert listing[0]["models"][0]["name"] == "Fictional_v9.safetensors"

        submitted = _submit(client, model="Fictional_v9.safetensors", width=768, height=768)
        task = _wait_for_terminal(client, submitted["task_id"])

    assert task["status"] == "completed"
    workflow = _sent_workflow(fake_comfy)
    assert _only(workflow, "CheckpointLoaderSimple")["ckpt_name"] == "Fictional_v9.safetensors"
    sampler = _only(workflow, "KSampler")
    assert (sampler["steps"], sampler["cfg"]) == (12, 5.0)
    assert (sampler["sampler_name"], sampler["scheduler"]) == ("euler", "normal")
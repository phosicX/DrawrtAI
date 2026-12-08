"""演示前预热（#10）：真把 checkpoint 跑热，而不是"发个请求就算预热"。

判据在**外部**：假 ComfyUI 收到的确实是一张 1 步、64×64 的最小图，模型名来自清单；
跑完之后 `/history` 条目被删掉，不留下带提示词的记录。
"""

from __future__ import annotations

from pathlib import Path

from app.core.config import Settings
from app.services.comfy import ComfyClient
from app.services.model_catalogue import WorkflowKind, load_catalogue
from app.services.warmup import warm_up
from tests.fake_comfy import SUCCESS, FakeComfyServer


def _client(server: FakeComfyServer) -> ComfyClient:
    return ComfyClient(server.base_url, request_timeout_s=5.0, probe_timeout_s=2.0)


def _sent_workflow(server: FakeComfyServer, index: int = 0) -> dict:
    return server.fake.requests[index]["prompt"]


def _node(workflow: dict, class_type: str) -> dict:
    return next(
        node
        for node in workflow.values()
        if isinstance(node, dict) and node.get("class_type") == class_type
    )


def test_warmup_defaults_to_the_manifest_model(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    fake_comfy.fake.reset(SUCCESS)
    catalogue = load_catalogue(settings.model_manifest_path)

    results = warm_up(
        _client(fake_comfy),
        catalogue,
        workflow_dir=settings.workflow_dir,
        timeout_s=10.0,
    )

    assert [result.ok for result in results] == [True]
    assert results[0].model == catalogue.default.name
    assert len(fake_comfy.fake.requests) == 1

    workflow = _sent_workflow(fake_comfy)
    checkpoint = _node(workflow, "CheckpointLoaderSimple")["inputs"]["ckpt_name"]
    assert checkpoint == f"{catalogue.default.name}.safetensors"
    # 预热不是为了出图：1 步、64×64 就够把 checkpoint 载进来。
    sampler = _node(workflow, "KSampler")["inputs"]
    latent = _node(workflow, "EmptyLatentImage")["inputs"]
    assert sampler["steps"] == 1
    assert (latent["width"], latent["height"]) == (64, 64)

    prompt_id = fake_comfy.fake.prompt_ids[0]
    assert prompt_id in fake_comfy.fake.history_deletes


def test_warmup_can_cover_both_workflow_kinds(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    fake_comfy.fake.reset(SUCCESS, SUCCESS)
    catalogue = load_catalogue(settings.model_manifest_path)
    merge = next(choice for choice in catalogue.choices if choice.workflow is WorkflowKind.MERGE)
    unet = next(choice for choice in catalogue.choices if choice.workflow is WorkflowKind.UNET)

    results = warm_up(
        _client(fake_comfy),
        catalogue,
        models=[merge.name, unet.name],
        workflow_dir=settings.workflow_dir,
        timeout_s=10.0,
    )

    assert [result.model for result in results] == [merge.name, unet.name]
    assert all(result.ok for result in results)
    assert len(fake_comfy.fake.requests) == 2

    # Merge 工作流只认 checkpoint；UNet 还要带专属 CLIP / VAE。
    assert _node(_sent_workflow(fake_comfy, 0), "CheckpointLoaderSimple")["inputs"][
        "ckpt_name"
    ] == f"{merge.name}.safetensors"
    unet_workflow = _sent_workflow(fake_comfy, 1)
    assert _node(unet_workflow, "CheckpointLoaderSimple")["inputs"]["ckpt_name"] == (
        f"{unet.name}.safetensors"
    )
    assert _node(unet_workflow, "CLIPLoader")["inputs"]["clip_name"] == (
        f"{unet.model.clip}.safetensors"
    )
    assert _node(unet_workflow, "VAELoader")["inputs"]["vae_name"] == (
        f"{unet.model.vae}.safetensors"
    )

    assert len(fake_comfy.fake.history_deletes) == 2


def test_unreachable_comfy_reports_failure_without_raising(
    settings: Settings, unused_port: int
) -> None:
    catalogue = load_catalogue(settings.model_manifest_path)
    client = ComfyClient(
        f"http://127.0.0.1:{unused_port}", request_timeout_s=1.0, probe_timeout_s=1.0
    )

    results = warm_up(client, catalogue, workflow_dir=settings.workflow_dir, timeout_s=1.0)

    assert len(results) == 1
    assert results[0].ok is False
    assert results[0].detail


def test_broken_template_is_reported_not_raised(
    settings: Settings, fake_comfy: FakeComfyServer, tmp_path: Path
) -> None:
    """模板缺失是部署错误；预热要把原因放进结果，而不是甩一个 traceback 给演示脚本。"""

    catalogue = load_catalogue(settings.model_manifest_path)

    results = warm_up(
        _client(fake_comfy),
        catalogue,
        workflow_dir=tmp_path / "missing-templates",
        timeout_s=1.0,
    )

    assert len(results) == 1
    assert results[0].ok is False
    assert results[0].detail is not None
    assert "模板" in results[0].detail
    # 连 ComfyUI 都不该被碰一下。
    assert fake_comfy.fake.requests == []
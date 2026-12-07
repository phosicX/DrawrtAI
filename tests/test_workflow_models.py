"""工作流模板注入：模型文件、专属 CLIP/VAE、默认采样参数（#3）。"""

from __future__ import annotations

from typing import Any

from app.core.config import DEFAULT_WORKFLOW_DIR
from app.services.model_catalogue import (
    DEFAULT_MODEL_MANIFEST,
    ModelChoice,
    ModelSpec,
    load_catalogue,
)
from app.services.workflow import TEMPLATE_NAMES, build_workflow


def _choice(name: str) -> ModelChoice:
    return load_catalogue(DEFAULT_MODEL_MANIFEST).resolve(name)


def _build(choice: ModelChoice, **overrides: Any) -> dict[str, Any]:
    return build_workflow(
        DEFAULT_WORKFLOW_DIR / TEMPLATE_NAMES[choice.workflow],
        positive="a cat",
        negative="nsfw",
        filename_prefix="drawrtai_t1",
        model=choice.model,
        sampler=choice.model.defaults,
        width=512,
        height=768,
        **overrides,
    )


def _only(workflow: dict[str, Any], class_type: str) -> dict[str, Any]:
    nodes = [node for node in workflow.values() if node.get("class_type") == class_type]
    assert len(nodes) == 1, (class_type, nodes)
    return nodes[0]["inputs"]


def test_merge_template_uses_the_checkpoint_and_overrides_sampler() -> None:
    workflow = _build(_choice("JuggernautXL_Ragnarok"))

    assert _only(workflow, "CheckpointLoaderSimple")["ckpt_name"] == (
        "JuggernautXL_Ragnarok.safetensors"
    )
    sampler = _only(workflow, "KSampler")
    assert sampler["sampler_name"] == "euler_ancestral"
    assert sampler["scheduler"] == "normal"
    assert (sampler["steps"], sampler["cfg"], sampler["denoise"]) == (25, 6, 1)
    latent = _only(workflow, "EmptyLatentImage")
    assert (latent["width"], latent["height"], latent["batch_size"]) == (512, 768, 1)

    texts = {
        node["inputs"]["text"]
        for node in workflow.values()
        if node.get("class_type") == "CLIPTextEncode"
    }
    assert texts == {"a cat", "nsfw"}


def test_unet_template_swaps_in_the_dedicated_clip_and_vae() -> None:
    workflow = _build(_choice("Anima_base-v1.0"))

    assert _only(workflow, "CheckpointLoaderSimple")["ckpt_name"] == (
        "Anima_base-v1.0.safetensors"
    )
    assert _only(workflow, "CLIPLoader")["clip_name"] == "anima_baseV10_txt.safetensors"
    assert _only(workflow, "VAELoader")["vae_name"] == "qwenImage_qwenImageVAE.safetensors"
    assert _only(workflow, "KSampler")["sampler_name"] == "euler_ancestral"
    assert _only(workflow, "SaveImageAdvanced")["filename_prefix"] == "drawrtai_t1"


def test_model_filename_suffix_is_not_doubled() -> None:
    spec = ModelSpec(
        name="custom-model.safetensors",
        defaults={
            "steps": 8,
            "cfg": 1,
            "sampler_name": "euler",
            "scheduler": "simple",
            "denoise": 1,
        },
        paint_style="anim",
    )
    merge = _choice("JuggernautXL_Ragnarok").workflow
    workflow = build_workflow(
        DEFAULT_WORKFLOW_DIR / TEMPLATE_NAMES[merge],
        positive="p",
        negative="n",
        filename_prefix="drawrtai_t2",
        model=spec,
        sampler=spec.defaults,
        width=512,
        height=512,
    )

    assert _only(workflow, "CheckpointLoaderSimple")["ckpt_name"] == "custom-model.safetensors"
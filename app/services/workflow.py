"""工作流模板：按**节点角色**（class_type + 图连线）定位，不写死节点 id。

两套出图模板由模型清单的 `workflow` 字段选择（#3）：
- `merge`：单一 checkpoint，CLIP/VAE 由 checkpoint 自带；
- `unet`：checkpoint + 清单里专属的 CLIP / VAE（Anima）。

第三套是超分（#72，ADR-0008）：`LoadImage → ImageUpscaleWithModel(UpscaleModelLoader) →
SaveImageAdvanced`。它不是"按模型选"的，而是任务种类选的（`kind=upscale`），所以不走
`TEMPLATE_NAMES`，由 `build_upscale_workflow()` 单独灌参——超分没有提示词、采样器与种子。

模型与采样默认值也在这里注入，保证模板里不会残留上一个模型的名字或参数。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from app.services.model_catalogue import ModelSpec, SamplerDefaults, WorkflowKind

MERGE_TEMPLATE_NAME = "[API] Txt2Img (Merge).json"
UNET_TEMPLATE_NAME = "[API] Txt2Img (UNet).json"
#: 超分模板（#72）。与两个出图模板一样用 `SaveImageAdvanced`：`_SAVE_CLASS_PREFIXES` 是前缀匹配。
UPSCALE_TEMPLATE_NAME = "[API] RealESRGAN.json"
TEMPLATE_NAMES: dict[WorkflowKind, str] = {
    WorkflowKind.MERGE: MERGE_TEMPLATE_NAME,
    WorkflowKind.UNET: UNET_TEMPLATE_NAME,
}

_SAVE_CLASS_PREFIXES = ("SaveImage",)
_TEXT_CLASS_PREFIX = "CLIPTextEncode"
_SAFETENSORS_SUFFIX = ".safetensors"

# 启动自检用的占位值：只校验模板结构，不会被提交给 ComfyUI。
_VALIDATION_TEXT = "drawrtai startup self-check"
_VALIDATION_PREFIX = "drawrtai_selfcheck"
_VALIDATION_IMAGE = "drawrtai_selfcheck.png"


class WorkflowTemplateError(Exception):
    """模板缺失或结构不符合预期：属于部署配置错误，错误信息要能直接读。"""


def load_template(template_path: Path) -> dict[str, Any]:
    if not template_path.is_file():
        raise WorkflowTemplateError(f"找不到工作流模板：{template_path}")
    try:
        data = json.loads(template_path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise WorkflowTemplateError(f"读不到工作流模板 {template_path.name}：{exc}") from exc
    except UnicodeDecodeError as exc:
        raise WorkflowTemplateError(
            f"工作流模板 {template_path.name} 不是 UTF-8 编码（请另存为 UTF-8）：{exc}"
        ) from exc
    except json.JSONDecodeError as exc:
        raise WorkflowTemplateError(
            f"工作流模板 {template_path.name} 不是合法 JSON：{exc}"
        ) from exc
    if not isinstance(data, dict) or not data:
        raise WorkflowTemplateError(f"工作流模板 {template_path.name} 为空或不是对象")
    return data


def validate_template(
    template_path: Path,
    *,
    model: ModelSpec,
    sampler: SamplerDefaults,
    width: int,
    height: int,
) -> None:
    """启动自检：用占位参数 dry-run 一次构建，与真实请求走同一套结构检查。

    尺寸用该模型的默认分辨率，而不是写死 1024：SD1.x 的 512 模板在 dry-run 里也该是合法的。
    模板结构错误或模型清单里的采样参数写错，都应当在启动时暴露（拒绝启动），
    而不是等第一次生成才由 `build_workflow()` 抛错、再被队列映射成 `E_COMFY_DOWN`。
    """

    build_workflow(
        template_path,
        positive=_VALIDATION_TEXT,
        negative=_VALIDATION_TEXT,
        filename_prefix=_VALIDATION_PREFIX,
        model=model,
        sampler=sampler,
        width=width,
        height=height,
    )


def validate_upscale_template(template_path: Path) -> None:
    """超分模板的启动自检：用占位文件名 dry-run 一次（#72）。

    与出图模板同理——模板缺失 / 少了某个节点 / 保存节点被改成预览节点，都应当在启动时
    拒绝启动，而不是等第一次超分才由 `build_upscale_workflow()` 抛错、再被队列映射成
    `E_COMFY_DOWN`。超分没有模型清单参与，所以这里的参数只有一个占位文件名。
    """

    build_upscale_workflow(
        template_path,
        image_name=_VALIDATION_IMAGE,
        filename_prefix=_VALIDATION_PREFIX,
    )


def save_node_ids(workflow: dict[str, Any]) -> list[str]:
    """模板里所有保存节点的 id（只从这些节点取结果，别把预览图当结果）。"""

    return [
        node_id
        for node_id, node in workflow.items()
        if isinstance(node, dict)
        and str(node.get("class_type", "")).startswith(_SAVE_CLASS_PREFIXES)
    ]


def build_workflow(
    template_path: Path,
    *,
    positive: str,
    negative: str,
    filename_prefix: str,
    model: ModelSpec,
    sampler: SamplerDefaults,
    width: int,
    height: int,
    count: int = 1,
    seed: int | None = None,
) -> dict[str, Any]:
    """把一次生成的参数灌进模板，返回可直接 POST 给 ComfyUI 的工作流。"""

    workflow = load_template(template_path)
    _, sampler_node = _find_single_node(workflow, "KSampler")
    sampler_inputs = _node_inputs(sampler_node, "KSampler")

    positive_node = _linked_node(workflow, sampler_inputs.get("positive"), "positive")
    negative_node = _linked_node(workflow, sampler_inputs.get("negative"), "negative")
    for role, node in (("positive", positive_node), ("negative", negative_node)):
        if not str(node.get("class_type", "")).startswith(_TEXT_CLASS_PREFIX):
            raise WorkflowTemplateError(f"KSampler 的 {role} 输入不是文本编码节点")

    latent_node = _linked_node(workflow, sampler_inputs.get("latent_image"), "latent_image")
    if latent_node.get("class_type") != "EmptyLatentImage":
        raise WorkflowTemplateError("KSampler 的 latent_image 输入不是 EmptyLatentImage")

    _apply_model(workflow, model)
    _apply_sampler(sampler_inputs, sampler)

    _node_inputs(positive_node, "positive")["text"] = positive
    _node_inputs(negative_node, "negative")["text"] = negative

    latent_inputs = _node_inputs(latent_node, "EmptyLatentImage")
    latent_inputs["batch_size"] = count
    latent_inputs["width"] = width
    latent_inputs["height"] = height
    if seed is not None:
        sampler_inputs["seed"] = seed

    saves = save_node_ids(workflow)
    if not saves:
        raise WorkflowTemplateError("工作流模板里没有保存节点（SaveImage*）")
    for node_id in saves:
        inputs = _node_inputs(workflow[node_id], f"SaveImage({node_id})")
        inputs["filename_prefix"] = filename_prefix

    return workflow


def model_filename(name: str) -> str:
    """清单里写的是不带后缀的文件名；ComfyUI 要带 `.safetensors`，且不能补两遍。"""

    return name if name.lower().endswith(_SAFETENSORS_SUFFIX) else f"{name}{_SAFETENSORS_SUFFIX}"


def build_upscale_workflow(
    template_path: Path,
    *,
    image_name: str,
    filename_prefix: str,
) -> dict[str, Any]:
    """把一次超分的两个参数灌进模板，返回可直接 POST 给 ComfyUI 的工作流（#72）。

    - `image_name` 是 `POST /upload/image` **返回**的文件名（源图已经送进 ComfyUI 的 input
      目录）：用返回值而不是请求里的固定名，覆盖行为由 ComfyUI 说了算（ADR-0008 决定 1）；
    - `filename_prefix` 与出图共用 `task_prefix(task_id)`：ADR-0005 的产物清理按它兜底删文件，
      两处前缀必须同源（`app/services/artifacts.py`）。

    超分**没有**提示词、采样器、种子与判定节点：模板里少一个角色就是部署配置错误。
    """

    workflow = load_template(template_path)
    _find_single_node(workflow, "UpscaleModelLoader")
    _find_single_node(workflow, "ImageUpscaleWithModel")
    _, loader_node = _find_single_node(workflow, "LoadImage")
    _node_inputs(loader_node, "LoadImage")["image"] = image_name

    saves = save_node_ids(workflow)
    if not saves:
        raise WorkflowTemplateError("超分模板里没有保存节点（SaveImage*）")
    for node_id in saves:
        inputs = _node_inputs(workflow[node_id], f"SaveImage({node_id})")
        inputs["filename_prefix"] = filename_prefix
    return workflow


def _apply_model(workflow: dict[str, Any], model: ModelSpec) -> None:
    _, checkpoint = _find_single_node(workflow, "CheckpointLoaderSimple")
    _node_inputs(checkpoint, "CheckpointLoaderSimple")["ckpt_name"] = model_filename(model.name)

    clip_nodes = _find_nodes(workflow, "CLIPLoader")
    vae_nodes = _find_nodes(workflow, "VAELoader")
    if len(clip_nodes) != len(vae_nodes) or (clip_nodes and len(clip_nodes) != 1):
        raise WorkflowTemplateError("工作流模板里的 CLIPLoader / VAELoader 数量对不上")

    if clip_nodes:
        if not model.clip or not model.vae:
            raise WorkflowTemplateError(
                f"模型 {model.name} 走 UNet 模板，但清单里缺 clip 或 vae"
            )
        _node_inputs(clip_nodes[0], "CLIPLoader")["clip_name"] = model_filename(model.clip)
        _node_inputs(vae_nodes[0], "VAELoader")["vae_name"] = model_filename(model.vae)


def _apply_sampler(inputs: dict[str, Any], sampler: SamplerDefaults) -> None:
    # 可选值以 app/models/sampling.py 的精选清单为准（#5 的前端契约）；清单里的默认值
    # 启动时就会被校验为其中一员。新增采样器要同时改那张表，前端从 /api/models 取，不另抄。
    inputs["steps"] = sampler.steps
    inputs["cfg"] = sampler.cfg
    inputs["sampler_name"] = sampler.sampler_name
    inputs["scheduler"] = sampler.scheduler
    inputs["denoise"] = sampler.denoise


def _find_nodes(workflow: dict[str, Any], class_type: str) -> list[dict[str, Any]]:
    return [
        node
        for node in workflow.values()
        if isinstance(node, dict) and node.get("class_type") == class_type
    ]


def _find_single_node(
    workflow: dict[str, Any], class_type: str
) -> tuple[str, dict[str, Any]]:
    matches = [
        (node_id, node)
        for node_id, node in workflow.items()
        if isinstance(node, dict) and node.get("class_type") == class_type
    ]
    if len(matches) != 1:
        raise WorkflowTemplateError(
            f"工作流模板里应当恰好有一个 {class_type} 节点，实际 {len(matches)} 个"
        )
    return matches[0]


def _linked_node(workflow: dict[str, Any], link: object, role: str) -> dict[str, Any]:
    if not isinstance(link, list) or not link or not isinstance(link[0], str):
        raise WorkflowTemplateError(f"KSampler 的 {role} 输入不是有效连线")
    node = workflow.get(link[0])
    if not isinstance(node, dict):
        raise WorkflowTemplateError(f"KSampler 的 {role} 连线指向不存在的节点 {link[0]}")
    return node


def _node_inputs(node: dict[str, Any], role: str) -> dict[str, Any]:
    inputs = node.get("inputs")
    if not isinstance(inputs, dict):
        raise WorkflowTemplateError(f"节点 {role} 缺少 inputs")
    return inputs

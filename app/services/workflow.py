"""工作流模板：按**节点角色**（class_type + 图连线）定位，不写死节点 id。

v0.1 只用 Merge 模板；模型清单与 UNet 模板（Anima）由 #3 接进来，这里保留的
`build_workflow()` 就是那个扩展点：新增角色时改这里，而不是散落到路由里。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

MERGE_TEMPLATE_NAME = "[API] Txt2Img (Merge).json"

_SAVE_CLASS_PREFIXES = ("SaveImage",)
_TEXT_CLASS_PREFIX = "CLIPTextEncode"
# 启动自检用的占位值：只校验模板结构，不会被提交给 ComfyUI。
_VALIDATION_TEXT = "drawrtai startup self-check"
_VALIDATION_PREFIX = "drawrtai_selfcheck"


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


def validate_template(template_path: Path) -> None:
    """启动自检：用占位参数 dry-run 一次构建，与真实请求走同一套结构检查。

    模板结构错误属于部署配置错误，应当在这里暴露（拒绝启动），而不是等第一次生成
    才由 `build_workflow()` 抛错、再被队列映射成 `E_COMFY_DOWN`。
    """

    build_workflow(
        template_path,
        positive=_VALIDATION_TEXT,
        negative=_VALIDATION_TEXT,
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
    width: int | None = None,
    height: int | None = None,
    count: int = 1,
    seed: int | None = None,
) -> dict[str, Any]:
    """把一次生成的参数灌进模板，返回可直接 POST 给 ComfyUI 的工作流。"""

    workflow = load_template(template_path)
    _, sampler = _find_single_node(workflow, "KSampler")
    sampler_inputs = _node_inputs(sampler, "KSampler")

    positive_node = _linked_node(workflow, sampler_inputs.get("positive"), "positive")
    negative_node = _linked_node(workflow, sampler_inputs.get("negative"), "negative")
    for role, node in (("positive", positive_node), ("negative", negative_node)):
        if not str(node.get("class_type", "")).startswith(_TEXT_CLASS_PREFIX):
            raise WorkflowTemplateError(f"KSampler 的 {role} 输入不是文本编码节点")

    latent_node = _linked_node(workflow, sampler_inputs.get("latent_image"), "latent_image")
    if latent_node.get("class_type") != "EmptyLatentImage":
        raise WorkflowTemplateError("KSampler 的 latent_image 输入不是 EmptyLatentImage")

    _node_inputs(positive_node, "positive")["text"] = positive
    _node_inputs(negative_node, "negative")["text"] = negative

    latent_inputs = _node_inputs(latent_node, "EmptyLatentImage")
    latent_inputs["batch_size"] = count
    if width is not None:
        latent_inputs["width"] = width
    if height is not None:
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


def _linked_node(
    workflow: dict[str, Any], link: object, role: str
) -> dict[str, Any]:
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
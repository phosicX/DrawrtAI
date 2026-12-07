"""工作流构造：按角色定位节点，不改模板文件本身。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from app.core.config import REPO_ROOT
from app.services.model_catalogue import DEFAULT_MODEL_MANIFEST, load_catalogue
from app.services.workflow import MERGE_TEMPLATE_NAME, WorkflowTemplateError, build_workflow

TEMPLATE = REPO_ROOT / "assets" / "workflow" / MERGE_TEMPLATE_NAME
MODEL = load_catalogue(DEFAULT_MODEL_MANIFEST).resolve("JuggernautXL_Ragnarok")


def _params(**overrides: Any) -> dict[str, Any]:
    params: dict[str, Any] = {
        "positive": "a cat",
        "negative": "blurry",
        "filename_prefix": "drawrtai_test",
        "model": MODEL.model,
        "sampler": MODEL.model.defaults,
        "width": 1024,
        "height": 1024,
    }
    params.update(overrides)
    return params


def _build(**overrides: Any) -> dict[str, Any]:
    return build_workflow(TEMPLATE, **_params(**overrides))


def _sampler(workflow: dict[str, Any]) -> dict[str, Any]:
    return next(node for node in workflow.values() if node.get("class_type") == "KSampler")


def _linked_inputs(workflow: dict[str, Any], role: str) -> dict[str, Any]:
    sampler = _sampler(workflow)
    node_id = sampler["inputs"][role][0]
    inputs = workflow[node_id]["inputs"]
    assert isinstance(inputs, dict)
    return inputs


def test_positive_and_negative_text_reach_the_linked_clip_nodes() -> None:
    workflow = _build(positive="a red fox", negative="worst quality")
    assert _linked_inputs(workflow, "positive")["text"] == "a red fox"
    assert _linked_inputs(workflow, "negative")["text"] == "worst quality"


def test_size_batch_and_seed_land_on_the_right_nodes() -> None:
    workflow = _build(width=768, height=512, count=3, seed=42)
    latent = _linked_inputs(workflow, "latent_image")
    assert (latent["width"], latent["height"]) == (768, 512)
    assert latent["batch_size"] == 3
    assert _sampler(workflow)["inputs"]["seed"] == 42


def test_filename_prefix_is_set_on_every_save_node() -> None:
    workflow = _build(filename_prefix="drawrtai_abc")
    save_nodes = [
        node
        for node in workflow.values()
        if str(node.get("class_type", "")).startswith("SaveImage")
    ]
    assert save_nodes
    assert all(node["inputs"]["filename_prefix"] == "drawrtai_abc" for node in save_nodes)


def test_template_file_is_not_mutated() -> None:
    _build(positive="should not leak")
    original = json.loads(TEMPLATE.read_text(encoding="utf-8"))
    sampler = _sampler(original)
    positive_id = sampler["inputs"]["positive"][0]
    assert original[positive_id]["inputs"]["text"] == ""


def test_missing_template_is_a_readable_error(tmp_path: Path) -> None:
    with pytest.raises(WorkflowTemplateError, match="找不到工作流模板"):
        build_workflow(tmp_path / "missing.json", **_params())


def test_broken_json_is_a_readable_error(tmp_path: Path) -> None:
    broken = tmp_path / "broken.json"
    broken.write_text("{not json", encoding="utf-8")
    with pytest.raises(WorkflowTemplateError, match="不是合法 JSON"):
        build_workflow(broken, **_params())


def test_non_utf8_template_is_a_readable_error(tmp_path: Path) -> None:
    """中文 Windows 下模板可能被存成 GBK：要报"编码不对"，而不是裸抛 UnicodeDecodeError。"""

    gbk = tmp_path / "gbk.json"
    gbk.write_bytes(json.dumps({"说明": "中文模板"}, ensure_ascii=False).encode("gbk"))
    with pytest.raises(WorkflowTemplateError, match="UTF-8"):
        build_workflow(gbk, **_params())


def test_missing_sampler_is_a_readable_error(tmp_path: Path) -> None:
    workflow = json.loads(TEMPLATE.read_text(encoding="utf-8"))
    workflow = {
        node_id: node
        for node_id, node in workflow.items()
        if node.get("class_type") != "KSampler"
    }
    template = tmp_path / "no_sampler.json"
    template.write_text(json.dumps(workflow), encoding="utf-8")
    with pytest.raises(WorkflowTemplateError, match="KSampler"):
        build_workflow(template, **_params())


def test_dangling_text_link_is_a_readable_error(tmp_path: Path) -> None:
    workflow = json.loads(TEMPLATE.read_text(encoding="utf-8"))
    sampler = _sampler(workflow)
    positive_id = sampler["inputs"]["positive"][0]
    del workflow[positive_id]
    template = tmp_path / "dangling.json"
    template.write_text(json.dumps(workflow), encoding="utf-8")
    with pytest.raises(WorkflowTemplateError, match="positive"):
        build_workflow(template, **_params())
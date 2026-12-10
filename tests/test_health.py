"""健康检查：服务活着就 200，ComfyUI 可达性只是字段。"""

from __future__ import annotations

import json
import shutil
from dataclasses import replace
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.core.config import DEFAULT_WORKFLOW_DIR, Settings
from app.main import create_app
from app.services.workflow import MERGE_TEMPLATE_NAME, UNET_TEMPLATE_NAME


def test_health_reports_reachable_fake_comfy(client) -> None:
    response = client.get("/api/health")
    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "ok"
    assert payload["version"] == "0.1.0"
    assert payload["comfy"]["configured"] is True
    assert payload["comfy"]["reachable"] is True


def test_health_says_whether_the_rewrite_is_configured(client, settings) -> None:
    """#7：没配改写 key 时普通模式必然 504，得让运维在健康检查里先看见。"""

    prompt = client.get("/api/health").json()["prompt"]
    assert prompt == {"rewrite_configured": True, "model": settings.prompt_model}

    without_key = replace(settings, prompt_key=None)
    with TestClient(create_app(without_key)) as bare:
        assert bare.get("/api/health").json()["prompt"]["rewrite_configured"] is False


def test_health_never_exposes_the_key(settings) -> None:
    """健康检查只说"配没配"，密钥本身不进任何响应。"""

    both_keys = replace(settings, review_key="test-review-key")
    with TestClient(create_app(both_keys)) as client:
        body = client.get("/api/health").text
    assert "test-prompt-key" not in body
    assert "test-review-key" not in body


def test_health_starts_without_comfy_configured(tmp_path: Path, settings: Settings) -> None:
    without_comfy = replace(settings, comfy_base_url=None, data_dir=tmp_path / "var")
    with TestClient(create_app(without_comfy)) as client:
        response = client.get("/api/health")
    assert response.status_code == 200
    comfy = response.json()["comfy"]
    assert comfy["configured"] is False
    assert comfy["reachable"] is False
    assert "未配置" in (comfy["detail"] or "")


def test_health_reports_unreachable_comfy(
    tmp_path: Path, unused_port: int, settings: Settings
) -> None:
    unreachable = replace(
        settings,
        comfy_base_url=f"http://127.0.0.1:{unused_port}",
        data_dir=tmp_path / "var",
        comfy_probe_timeout_s=1.0,
    )
    with TestClient(create_app(unreachable)) as client:
        response = client.get("/api/health")
    assert response.status_code == 200
    comfy = response.json()["comfy"]
    assert comfy["configured"] is True
    assert comfy["reachable"] is False
    assert comfy["detail"]


def test_static_skeleton_page_is_served(client) -> None:
    response = client.get("/")
    assert response.status_code == 200
    assert "DrawrtAI" in response.text


def _startup_refusal(settings: Settings, tmp_path: Path, workflow_dir: Path) -> str:
    """以给定模板目录启动应用，返回"拒绝启动"的完整原因（启动必须抛错）。"""

    broken = replace(
        settings,
        comfy_base_url=None,
        data_dir=tmp_path / "var",
        workflow_dir=workflow_dir,
    )
    with pytest.raises(RuntimeError, match="工作流模板不可用") as exc_info, TestClient(
        create_app(broken)
    ):
        pass
    return str(exc_info.value)


def test_missing_workflow_template_refuses_to_start(
    tmp_path: Path, settings: Settings
) -> None:
    """模板缺失是部署配置错误：启动时拒绝（可读原因），而不是等第一次生成才报。"""

    message = _startup_refusal(settings, tmp_path, tmp_path / "no-such-dir")

    assert "找不到工作流模板" in message


def test_structurally_broken_workflow_template_refuses_to_start(
    tmp_path: Path, settings: Settings
) -> None:
    """合法 JSON 但结构不对（缺 KSampler）同样是部署配置错误：启动即失败，不留到第一次生成。"""

    workflow = json.loads((DEFAULT_WORKFLOW_DIR / MERGE_TEMPLATE_NAME).read_text(encoding="utf-8"))
    broken = {
        node_id: node
        for node_id, node in workflow.items()
        if node.get("class_type") != "KSampler"
    }
    template_dir = tmp_path / "workflow"
    template_dir.mkdir()
    shutil.copy(
        DEFAULT_WORKFLOW_DIR / UNET_TEMPLATE_NAME, template_dir / UNET_TEMPLATE_NAME
    )
    (template_dir / MERGE_TEMPLATE_NAME).write_text(json.dumps(broken), encoding="utf-8")

    message = _startup_refusal(settings, tmp_path, template_dir)

    assert "KSampler" in message
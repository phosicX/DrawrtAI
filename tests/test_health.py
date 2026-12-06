"""健康检查：服务活着就 200，ComfyUI 可达性只是字段。"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.main import create_app


def test_health_reports_reachable_fake_comfy(client) -> None:
    response = client.get("/api/health")
    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "ok"
    assert payload["version"] == "0.1.0"
    assert payload["comfy"]["configured"] is True
    assert payload["comfy"]["reachable"] is True


def test_health_starts_without_comfy_configured(tmp_path: Path) -> None:
    settings = Settings(comfy_base_url=None, data_dir=tmp_path / "var")
    with TestClient(create_app(settings)) as client:
        response = client.get("/api/health")
    assert response.status_code == 200
    comfy = response.json()["comfy"]
    assert comfy["configured"] is False
    assert comfy["reachable"] is False
    assert "未配置" in (comfy["detail"] or "")


def test_health_reports_unreachable_comfy(tmp_path: Path, unused_port: int) -> None:
    settings = Settings(
        comfy_base_url=f"http://127.0.0.1:{unused_port}",
        data_dir=tmp_path / "var",
        comfy_probe_timeout_s=1.0,
    )
    with TestClient(create_app(settings)) as client:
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


def test_missing_workflow_template_refuses_to_start(tmp_path: Path) -> None:
    """模板缺失是部署配置错误：启动时拒绝（可读原因），而不是等第一次生成才报。"""

    settings = Settings(
        comfy_base_url=None,
        data_dir=tmp_path / "var",
        workflow_dir=tmp_path / "no-such-dir",
    )
    with pytest.raises(RuntimeError, match="工作流模板不可用"), TestClient(create_app(settings)):
        pass
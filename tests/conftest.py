"""共享 fixture：假 ComfyUI 服务、指向它的 Settings、TestClient。"""

from __future__ import annotations

import socket
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.core.config import REPO_ROOT, Settings
from app.main import create_app
from tests.fake_comfy import FakeComfyServer

WORKFLOW_DIR = REPO_ROOT / "assets" / "workflow"


@pytest.fixture
def fake_comfy() -> Iterator[FakeComfyServer]:
    with FakeComfyServer() as server:
        yield server


@pytest.fixture
def settings(tmp_path: Path, fake_comfy: FakeComfyServer) -> Settings:
    return Settings(
        comfy_base_url=fake_comfy.base_url,
        data_dir=tmp_path / "var",
        workflow_dir=WORKFLOW_DIR,
        comfy_request_timeout_s=5.0,
        comfy_poll_timeout_s=10.0,
        comfy_probe_timeout_s=2.0,
        poll_interval_s=0.02,
    )


@pytest.fixture
def client(settings: Settings) -> Iterator[TestClient]:
    with TestClient(create_app(settings)) as test_client:
        yield test_client


@pytest.fixture
def unused_port() -> int:
    """拿一个刚释放的本地端口，用来模拟"连不上"。"""

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])
"""共享 fixture：假 ComfyUI 服务、指向它的 Settings、TestClient。"""

from __future__ import annotations

import os
import socket
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.core.config import REPO_ROOT, Settings
from app.db.engine import build_engine
from app.db.models import Base
from tests.fake_comfy import FakeComfyServer
from tests.fake_llm import FakeLlmServer
from tests.helpers import make_client, sqlite_database_url

WORKFLOW_DIR = REPO_ROOT / "assets" / "workflow"


@pytest.fixture(autouse=True, scope="session")
def _bypass_system_proxy_for_loopback() -> Iterator[None]:
    """测试里的假服务都在回环地址；系统代理不能截走它们（#106 实测偶发 502）。"""

    names = ("NO_PROXY", "no_proxy")
    saved = {name: os.environ.get(name) for name in names}
    loopback = ("127.0.0.1", "localhost", "::1")
    for name in names:
        existing = os.environ.get(name) or ""
        parts = [part.strip() for part in existing.split(",") if part.strip()]
        os.environ[name] = ",".join(dict.fromkeys([*parts, *loopback]))
    try:
        yield
    finally:
        for name, value in saved.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


@pytest.fixture
def fake_comfy() -> Iterator[FakeComfyServer]:
    with FakeComfyServer() as server:
        yield server


@pytest.fixture
def fake_llm() -> Iterator[FakeLlmServer]:
    with FakeLlmServer() as server:
        yield server


@pytest.fixture
def settings(
    tmp_path: Path, fake_comfy: FakeComfyServer, fake_llm: FakeLlmServer
) -> Settings:
    resolved = Settings(
        comfy_base_url=fake_comfy.base_url,
        database_url=sqlite_database_url(tmp_path),
        data_dir=tmp_path / "var",
        workflow_dir=WORKFLOW_DIR,
        comfy_request_timeout_s=5.0,
        comfy_poll_timeout_s=10.0,
        comfy_probe_timeout_s=2.0,
        poll_interval_s=0.02,
        # 普通模式的改写走本地假 LLM（#7）：真 key 不进测试，也不会打到外网。
        llm_base_url=fake_llm.base_url,
        prompt_key="test-prompt-key",
        prompt_timeout_s=5.0,
        # bcrypt cost 4：测试里只关心"对/不对"，不关心抗暴力破解的强度（ADR-0006 §2）。
        bcrypt_rounds=4,
        session_cleanup_interval_s=3600.0,
        # 图片清理跑不跑由用例显式调用 purge_expired() 决定，别让后台线程插进来。
        image_cleanup_interval_s=3600.0,
        # 旧用例不关心 RAG；检索层测试显式打开（并指向假 embedding / 临时 LanceDB）。
        rag_enabled=False,
    )
    # 应用本身不建表（应用账号没有 DDL 权限）；测试里模拟"运维已经跑过 db/schema.sql"。
    # 放在 settings 里而不是 client 里：不少用例直接用 create_app(settings) 起应用，
    # 它们同样需要表在。
    engine = build_engine(resolved)
    Base.metadata.create_all(engine)
    engine.dispose()
    return resolved


@pytest.fixture
def client(settings: Settings) -> Iterator[TestClient]:
    """默认已登录的客户端（ADR-0006 后果：v0.1 用例要带会话）。"""

    with make_client(settings) as test_client:
        yield test_client


@pytest.fixture
def anon_client(settings: Settings) -> Iterator[TestClient]:
    """游客视角：没有会话 cookie。"""

    with make_client(settings, login=False) as test_client:
        yield test_client


@pytest.fixture
def unused_port() -> int:
    """拿一个刚释放的本地端口，用来模拟"连不上"。"""

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])

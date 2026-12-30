"""演示脚本（#10）：起服务 → 预热 →（可选）冒烟，失败即停并打印原因。

脚本真起一个 uvicorn 进程，所以这里用假 ComfyUI + 真子进程验证编排本身；
Windows + pwsh 才跑（CI 在 Linux 上跳过）。
"""

from __future__ import annotations

import os
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

from app.core.config import DEFAULT_DATA_DIR, Settings
from app.db.engine import build_engine
from app.db.models import Base
from tests.fake_comfy import SUCCESS, FakeComfyServer
from tests.helpers import sqlite_database_url

REPO_ROOT = Path(__file__).resolve().parents[1]
# 演示脚本是 Windows PowerShell 5.1 兼容的：有 pwsh 用 pwsh，没有就用系统自带的 powershell。
POWERSHELL = shutil.which("pwsh") or shutil.which("powershell")

powershell_only = pytest.mark.skipif(
    os.name != "nt" or POWERSHELL is None,
    reason="demo.ps1 只在 Windows + PowerShell 上运行",
)


@pytest.fixture(autouse=True)
def demo_database(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """demo.ps1 真起后端；v0.2 起后端启动要数据库。

    测试里模拟"运维跑过 db/schema.sql"：用 tmp_path 下 SQLite 文件库建好表，再把
    `DATABASE_URL` 放进子进程环境（`_run_demo` 会继承 os.environ）。这样没有 MySQL 的
    机器也能跑，且不依赖各人 `.env`。

    #121：运行期数据目录与向量目录也必须指到 tmp_path——否则子进程读到 `.env`/默认的
    `data_dir=var`，启动清扫会用空 SQLite 库里查不到的 id 把仓库 `var/` 的真实图片移走。
    """

    database_url = sqlite_database_url(tmp_path, filename="demo.sqlite3")
    engine = build_engine(Settings(database_url=database_url))
    Base.metadata.create_all(engine)
    engine.dispose()
    monkeypatch.setenv("DATABASE_URL", database_url)
    monkeypatch.setenv("DRAWRTAI_DATA_DIR", str(tmp_path / "var"))
    monkeypatch.setenv("DRAWRTAI_LANCEDB_PATH", str(tmp_path / "lancedb"))


def test_demo_env_points_runtime_data_dir_to_tmp(
    demo_database: None, tmp_path: Path
) -> None:
    """#121：demo 子进程会读到的 env 让 data_dir / 向量目录落在 tmp_path，不是仓库 var/。"""

    resolved = Settings.from_env()
    assert resolved.data_dir == tmp_path / "var"
    assert resolved.data_dir != DEFAULT_DATA_DIR
    assert resolved.effective_lancedb_path() == tmp_path / "lancedb"


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _run_demo(*args: str, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    command = [
        str(POWERSHELL),
        "-NoProfile",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        str(REPO_ROOT / "scripts" / "demo.ps1"),
        *args,
    ]
    merged = os.environ.copy()
    merged.update(env)
    return subprocess.run(
        command,
        cwd=REPO_ROOT,
        env=merged,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=180,
    )


def _wait_port_closed(port: int, timeout: float = 10.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.settimeout(0.5)
            if sock.connect_ex(("127.0.0.1", port)) != 0:
                return True
        time.sleep(0.2)
    return False


@powershell_only
def test_demo_starts_backend_then_warms_up(
    fake_comfy: FakeComfyServer, tmp_path: Path
) -> None:
    fake_comfy.fake.reset(SUCCESS)
    app_port = _free_port()

    result = _run_demo(
        "-Port",
        str(app_port),
        "-SkipSmoke",
        "-NoWait",
        "-Python",
        sys.executable,
        "-LogDir",
        str(tmp_path / "logs"),
        env={"COMFY_BASE_URL": fake_comfy.base_url},
    )

    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    # 顺序：先健康检查，再预热，最后才是 READY。
    assert output.index("backend is healthy") < output.index("warmup ok")
    assert "DEMO READY" in output
    assert len(fake_comfy.fake.requests) == 1  # 预热真的打到了 ComfyUI
    assert _wait_port_closed(app_port), f"demo 退出后 {app_port} 还在监听"


@powershell_only
def test_demo_stops_when_comfyui_is_unreachable(tmp_path: Path) -> None:
    """ComfyUI 不可达要在第 1 步就停：否则后续步骤会被跳过，脚本却报 READY。"""

    app_port = _free_port()
    dead_comfy = _free_port()

    result = _run_demo(
        "-Port",
        str(app_port),
        "-SkipSmoke",
        "-NoWait",
        "-Python",
        sys.executable,
        "-LogDir",
        str(tmp_path / "logs"),
        env={"COMFY_BASE_URL": f"http://127.0.0.1:{dead_comfy}"},
    )

    output = result.stdout + result.stderr
    assert result.returncode == 1, output
    assert "DEMO FAIL" in output
    assert "ComfyUI is unreachable" in output
    # 失败即停：不继续走到 READY，且把自己起的后端停掉。
    assert "DEMO READY" not in output
    assert _wait_port_closed(app_port), f"失败路径没有停掉 {app_port} 上的后端"

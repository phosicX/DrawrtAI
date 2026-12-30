r"""MCP 只读服务入口（#109，ADR-0009 §5 决定 25–27）。

独立进程，跑 Streamable HTTP（不挂进 FastAPI）。默认只监听 `127.0.0.1:8765`；
非回环监听必须设置 `DRAWRTAI_MCP_TOKEN`，否则进程以退出码 2 拒绝启动。

用法（在仓库根）：

    .\.venv\Scripts\python.exe scripts\mcp_server.py

接入说明见 `docs/mcp.md`；演示用客户端冒烟见 `scripts/mcp_smoke.py`。
"""

from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from app.services.mcp_server import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())

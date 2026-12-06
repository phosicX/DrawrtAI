"""进程内运行时：把配置、ComfyUI 客户端与任务服务装在一起。

路由只通过 `request.app.state.runtime` 拿它，不自己 new 服务，便于测试整体替换。
"""

from __future__ import annotations

from app.core.config import Settings
from app.core.logging import setup_logging
from app.models.api import QueueResponse
from app.services.comfy import ComfyClient
from app.services.queue import TaskService


class Runtime:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.comfy = ComfyClient(
            settings.comfy_base_url,
            request_timeout_s=settings.comfy_request_timeout_s,
            probe_timeout_s=settings.comfy_probe_timeout_s,
        )
        self.tasks = TaskService(settings, self.comfy)

    def start(self) -> None:
        setup_logging()
        self.tasks.start()

    def stop(self) -> None:
        self.tasks.stop()

    def queue_overview(self) -> QueueResponse:
        return QueueResponse(
            waiting=self.tasks.waiting_count(),
            running=self.tasks.running_count() > 0,
        )
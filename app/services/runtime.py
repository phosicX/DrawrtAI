"""进程内运行时：把配置、ComfyUI 客户端与任务服务装在一起。

路由只通过 `request.app.state.runtime` 拿它，不自己 new 服务，便于测试整体替换。
"""

from __future__ import annotations

from app.core.config import Settings
from app.core.logging import setup_logging
from app.services.comfy import ComfyClient
from app.services.images import ImageStore
from app.services.queue import TaskService
from app.services.workflow import (
    MERGE_TEMPLATE_NAME,
    WorkflowTemplateError,
    validate_template,
)


class Runtime:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.comfy = ComfyClient(
            settings.comfy_base_url,
            request_timeout_s=settings.comfy_request_timeout_s,
            probe_timeout_s=settings.comfy_probe_timeout_s,
        )
        self.images = ImageStore(settings)
        self.tasks = TaskService(settings, self.comfy, self.images)

    def start(self) -> None:
        setup_logging()
        self._validate_workflow_templates()
        self.tasks.start()
        self.images.start()

    def stop(self) -> None:
        self.images.stop()
        self.tasks.stop()

    def _validate_workflow_templates(self) -> None:
        """模板缺失/损坏/结构不符都是部署配置错误：启动时拒绝，而不是等第一次生成才报。

        v0.1 只消费 Merge 模板；#3 接入 UNet 模板时，在这里一并校验。
        """

        try:
            validate_template(self.settings.workflow_dir / MERGE_TEMPLATE_NAME)
        except WorkflowTemplateError as exc:
            raise RuntimeError(f"工作流模板不可用，服务拒绝启动：{exc}") from exc
"""任务与串行 worker（ADR-0001：一个进程、一个 worker、一次只跑一个工作流）。

任务状态放内存，图片落磁盘。v0.1 不引入数据库；进程重启丢队列是已接受的行为。
排队位置、队列上限与等待秒数的完整语义在 #8 收口，这里只提供最小可用的顺序与计数。
"""

from __future__ import annotations

import logging
import queue
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.core.config import Settings
from app.core.errors import ApiError, ErrorCode
from app.core.logging import prompt_fingerprint
from app.models.api import GenerateRequest, TaskStatus
from app.services.comfy import ComfyClient, ComfyFailure
from app.services.review import ReviewUnavailable, parse_verdicts
from app.services.workflow import (
    MERGE_TEMPLATE_NAME,
    WorkflowTemplateError,
    build_workflow,
    save_node_ids,
)

logger = logging.getLogger("drawrtai")


@dataclass(slots=True)
class ImageRecord:
    """一张图。命中审核的图**从不落盘**（`path=None`），只保留占位图与拦截标记。"""

    index: int
    path: Path | None
    blocked: bool = False


@dataclass(slots=True)
class Task:
    id: str
    request: GenerateRequest
    status: TaskStatus
    created_at: datetime
    sequence: int
    started_at: datetime | None = None
    finished_at: datetime | None = None
    images: list[ImageRecord] = field(default_factory=list)
    error: ApiError | None = None
    degraded: bool = False


class TaskService:
    def __init__(self, settings: Settings, comfy: ComfyClient) -> None:
        self._settings = settings
        self._comfy = comfy
        self._tasks: dict[str, Task] = {}
        self._queue: queue.Queue[str | None] = queue.Queue()
        self._lock = threading.Lock()
        self._sequence = 0
        self._worker: threading.Thread | None = None

    # ---- 生命周期 ---------------------------------------------------------
    def start(self) -> None:
        with self._lock:
            if self._worker is not None:
                return
            self._worker = threading.Thread(
                target=self._worker_loop, name="drawrtai-worker", daemon=True
            )
            self._worker.start()

    def stop(self) -> None:
        with self._lock:
            worker = self._worker
            self._worker = None
        self._queue.put(None)
        if worker is not None:
            worker.join(timeout=10)

    # ---- 对外查询 ---------------------------------------------------------
    def submit(self, request: GenerateRequest) -> Task:
        with self._lock:
            self._sequence += 1
            task = Task(
                id=uuid.uuid4().hex,
                request=request,
                status=TaskStatus.QUEUED,
                created_at=datetime.now(UTC),
                sequence=self._sequence,
            )
            self._tasks[task.id] = task
        self._queue.put(task.id)
        logger.info(
            "task queued id=%s mode=%s count=%d prompt_fp=%s",
            task.id,
            request.mode.value,
            request.count,
            prompt_fingerprint(request.prompt),
        )
        return task

    def get(self, task_id: str) -> Task | None:
        with self._lock:
            return self._tasks.get(task_id)

    def queue_position(self, task: Task) -> int:
        """前方还有多少个仍在排队的任务（正在生成的那个不算在"前方"）。"""

        with self._lock:
            return sum(
                1
                for other in self._tasks.values()
                if other.status is TaskStatus.QUEUED and other.sequence < task.sequence
            )

    def waiting_count(self) -> int:
        return self._count(TaskStatus.QUEUED)

    def running_count(self) -> int:
        return self._count(TaskStatus.GENERATING)

    def find_image(self, task_id: str, index: int) -> ImageRecord | None:
        """按任务号与序号取一张图；被拦截的记录也返回，好让取图端点报 `E_BLOCKED_IMG`。"""

        task = self.get(task_id)
        if task is None:
            return None
        record = next((image for image in task.images if image.index == index), None)
        if record is None:
            return None
        if record.blocked:
            return record
        if record.path is None or not record.path.is_file():
            return None
        return record

    def _count(self, status: TaskStatus) -> int:
        with self._lock:
            return sum(1 for task in self._tasks.values() if task.status is status)

    # ---- worker -----------------------------------------------------------
    def _worker_loop(self) -> None:
        while True:
            task_id = self._queue.get()
            try:
                if task_id is None:
                    return
                task = self.get(task_id)
                if task is not None:
                    self._execute(task)
            except Exception:  # noqa: BLE001 - worker 绝不能被单个任务打死
                logger.exception("worker crashed on task %s", task_id)
            finally:
                self._queue.task_done()

    def _execute(self, task: Task) -> None:
        self._set_status(task, TaskStatus.GENERATING)
        logger.info(
            "task started id=%s prompt_fp=%s",
            task.id,
            prompt_fingerprint(task.request.prompt),
        )
        try:
            workflow = build_workflow(
                self._settings.workflow_dir / MERGE_TEMPLATE_NAME,
                positive=task.request.prompt,
                negative=task.request.negative_prompt or "",
                filename_prefix=f"drawrtai_{task.id}",
                width=task.request.width,
                height=task.request.height,
                count=task.request.count,
                seed=task.request.seed,
            )
            prompt_id = self._comfy.submit(workflow, client_id=task.id)
            entry = self._wait_for_history(prompt_id)
            records = self._collect_images(task, workflow, entry)
            blocked_count = sum(1 for record in records if record.blocked)
            with self._lock:
                task.images = records
                task.status = TaskStatus.BLOCKED if blocked_count else TaskStatus.COMPLETED
                task.finished_at = datetime.now(UTC)
            logger.info(
                "task done id=%s prompt_id=%s status=%s images=%d blocked=%d",
                task.id,
                prompt_id,
                task.status.value,
                len(records),
                blocked_count,
            )
        except (ComfyFailure, WorkflowTemplateError) as exc:
            self._fail(task, self._to_api_error(exc))
        except ReviewUnavailable as exc:
            # 判定拿不到就拒绝（ADR-0002 决定 6）：不下载、不放行、不猜像素。
            self._fail(task, ApiError(ErrorCode.E_REVIEW_DOWN, detail=exc.detail))
        except OSError as exc:
            logger.exception("task disk failure id=%s", task.id)
            self._fail(task, ApiError(ErrorCode.E_COMFY_DOWN, "图片落盘失败", detail=str(exc)))
        except Exception as exc:  # noqa: BLE001 - 意外异常也必须让任务结清
            # 八码里没有"内部错误"：失败码维持 E_COMFY_DOWN，完整堆栈只进日志（ADR-0004）。
            logger.exception("task failed unexpectedly id=%s", task.id)
            self._fail(
                task,
                ApiError(
                    ErrorCode.E_COMFY_DOWN,
                    "生成失败，请稍后重试",
                    detail=type(exc).__name__,
                ),
            )

    def _wait_for_history(self, prompt_id: str) -> dict[str, Any]:
        deadline = time.monotonic() + self._settings.comfy_poll_timeout_s
        while time.monotonic() < deadline:
            entry = self._comfy.history(prompt_id)
            if entry is not None:
                status = entry.get("status")
                if isinstance(status, dict) and status.get("status_str") == "error":
                    raise ComfyFailure("bad_response", "ComfyUI 报告执行失败")
                return entry
            time.sleep(self._settings.poll_interval_s)
        raise ComfyFailure("timeout", "等待 ComfyUI 结果超时")

    def _collect_images(
        self, task: Task, workflow: dict[str, Any], entry: dict[str, Any]
    ) -> list[ImageRecord]:
        """先判读 L2 再落盘：命中的图一次都不下载，拿不到判定就一张都不落（§6、ADR-0002）。"""

        image_specs = _output_images(workflow, entry)
        if not image_specs:
            raise ComfyFailure("bad_response", "/history 里没有可用的图片输出")
        verdicts = parse_verdicts(workflow, entry, expected_count=len(image_specs))

        directory = self._settings.data_dir / "images" / task.id
        records: list[ImageRecord] = []
        for spec, verdict in zip(image_specs, verdicts, strict=True):
            if verdict.blocked:
                # 只记结论与检出标签（verdict.hits 的 label），不记提示词、不记图片；
                # 命中图从未取回，所以也没有 sha256 可记。
                logger.warning(
                    "l2 blocked task=%s index=%d max_score=%.3f hits=%s",
                    task.id,
                    verdict.index,
                    verdict.max_score,
                    ",".join(verdict.labels) or "-",
                )
                records.append(ImageRecord(index=verdict.index, path=None, blocked=True))
                continue
            data = self._comfy.fetch_image(spec)
            directory.mkdir(parents=True, exist_ok=True)
            path = directory / f"{verdict.index:02d}.png"
            partial = path.with_suffix(".png.part")
            partial.write_bytes(data)
            partial.replace(path)
            records.append(ImageRecord(index=verdict.index, path=path))
        return records

    def _set_status(self, task: Task, status: TaskStatus) -> None:
        with self._lock:
            task.status = status
            if status is TaskStatus.GENERATING:
                task.started_at = datetime.now(UTC)

    def _fail(self, task: Task, error: ApiError) -> None:
        with self._lock:
            task.error = error
            task.status = TaskStatus.FAILED
            task.finished_at = datetime.now(UTC)
        logger.warning(
            "task failed id=%s code=%s detail=%s", task.id, error.code.value, error.detail
        )

    @staticmethod
    def _to_api_error(exc: ComfyFailure | WorkflowTemplateError) -> ApiError:
        # 启动自检（app/services/runtime.py）已经挡住模板结构错误；这里只兜底
        # "运行期模板被替换"这种边缘情况——八码里没有部署配置错误码，绝不裸抛 500。
        # 映射到 E_COMFY_DOWN 的取舍见 ADR-0004。
        if isinstance(exc, WorkflowTemplateError):
            return ApiError(ErrorCode.E_COMFY_DOWN, "工作流模板不可用", detail=str(exc))
        messages = {
            "timeout": "生成超时，请稍后再试",
            "unreachable": "连不上图像生成服务",
            "http": "图像生成服务返回错误",
            "bad_response": "图像生成服务返回了无法解析的结果",
        }
        return ApiError(ErrorCode.E_COMFY_DOWN, messages.get(exc.kind), detail=exc.detail)


def _output_images(workflow: dict[str, Any], entry: dict[str, Any]) -> list[dict[str, Any]]:
    """按保存节点的固定顺序摊平 `/history` 里的图片描述。

    v0.1 一个任务就是一个批次：摊平后的第 i 张，正好是 verdict 里的 `index = i`。
    """

    outputs = entry.get("outputs")
    if not isinstance(outputs, dict):
        raise ComfyFailure("bad_response", "/history 缺少 outputs")

    save_ids = save_node_ids(workflow)
    node_ids = [node_id for node_id in outputs if node_id in save_ids] or list(outputs)
    node_ids.sort(key=_node_sort_key)

    images: list[dict[str, Any]] = []
    for node_id in node_ids:
        node_output = outputs.get(node_id)
        if not isinstance(node_output, dict):
            continue
        node_images = node_output.get("images")
        if not isinstance(node_images, list):
            continue
        images.extend(image for image in node_images if isinstance(image, dict))
    return images


def _node_sort_key(node_id: str) -> tuple[int, str]:
    try:
        return (int(node_id), node_id)
    except ValueError:
        return (1 << 30, node_id)
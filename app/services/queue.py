"""任务与串行 worker（ADR-0001：一个进程、一个 worker、一次只跑一个工作流）。

任务状态放内存，图片落磁盘。v0.1 不引入数据库；进程重启丢队列是已接受的行为。

队列语义（#8）都在这里收口：单 worker 保证同一时刻只有一个 `generating`；`queue_status()`
一次加锁算出「前方还有几个在排队 + 还要等多少秒」；`submit()` 在排队数达到 `QUEUE_MAX` 时
立刻抛 `E_QUEUE_FULL`，不入队。语义说明见 `docs/api.md` §2.1。

v0.3（#72）起队列里混入第二种任务：`kind=upscale`（ADR-0008）。它与出图共用同一个 worker，
但**在判定解析之前分流**（超分模板里没有 Nudenet 节点），并且按自己的口径估时。
"""

from __future__ import annotations

import logging
import queue
import secrets
import threading
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from app.core.config import Settings
from app.core.errors import ApiError, ErrorCode
from app.core.logging import prompt_fingerprint
from app.models.api import GenerateMode, GenerateRequest, TaskKind, TaskStatus
from app.models.sampling import SAMPLER_SET, SCHEDULER_SET
from app.services.artifacts import ArtifactRef, ComfyArtifacts, task_prefix
from app.services.comfy import ComfyClient, ComfyFailure, wait_for_result
from app.services.images import ImageGone, ImageLibrary, ImageMetadata, ImageNotFound
from app.services.llm import REASON_AUTH
from app.services.model_catalogue import (
    ModelCatalogue,
    ModelChoice,
    SamplerDefaults,
    UnknownModelError,
)
from app.services.prompt import (
    REASON_UNCONFIGURED,
    FinalPrompts,
    LlmRewriter,
    PromptTemplate,
    RewriteAnswer,
    RewriteUnavailable,
    RewrittenPrompts,
    direct_prompts,
    rewritten_prompts,
    template_for,
)
from app.services.review import ReviewUnavailable, parse_verdicts
from app.services.text_gate import GateDecision, TextGate, describe_categories
from app.services.workflow import (
    TEMPLATE_NAMES,
    UPSCALE_TEMPLATE_NAME,
    WorkflowTemplateError,
    build_upscale_workflow,
    build_workflow,
    save_node_ids,
)

logger = logging.getLogger("drawrtai")


@dataclass(slots=True)
class ImageRecord:
    """一张图在任务里的位置与身份。

    `ordinal` 是该任务内的原始序号（0 起，命中图的序号也保留）；`id` 是 `image` 表的主键。
    命中审核的图**没有行、没有 id**（`id=None`），所以也取不回来——两者是同一个事实。

    `upscalable` 由任务种类决定（#72）：出图任务的图能超分，超分产物不能（ADR-0008 决定 4）。
    """

    ordinal: int
    id: int | None
    upscalable: bool = True


@dataclass(frozen=True, slots=True)
class QueuePosition:
    """一张任务卡的队列视角：前面还有几个在排队、预计还要等多少秒。

    两个字段来自**同一次加锁采样**，避免页面把两个瞬间的数字拼在一起。注意两者量的不是一回事：
    正在生成的那张不占「前方」的名额，但占时间——所以队首任务完全可能是「前方 0 个任务，约 12 秒」。
    """

    position: int
    estimated_wait_s: int


# 还没轮到结束、会挡在别人前面的状态；终态（completed / failed / blocked）不构成等待。
_ONGOING = frozenset({TaskStatus.QUEUED, TaskStatus.GENERATING})

# 只有高级模式接受的字段（种子也是：普通模式复现不是本版契约的一部分）。
_ADVANCED_ONLY_PARAMS = ("seed", "steps", "cfg", "sampler_name", "scheduler", "denoise")

#: 由服务端随机的种子上限；和 API 契约一致（2^32−1，避免前端 53 位精度截断）。
_MAX_RANDOM_SEED = 2**32 - 1


def upscale_upload_name(image_id: int) -> str:
    """超分源图在 ComfyUI input 目录里的**固定**文件名（ADR-0008 决定 1）。

    固定 + `overwrite=true` 才保证"每张源图最多留一个文件"：ComfyUI 在没开覆盖时会为了避让
    同名文件而加 ` (1)` 后缀，超分几次就堆几份。远端后端删不掉这些文件，只能做到有界。
    """

    return f"drawrtai_up_{image_id}.png"


@dataclass(slots=True)
class Task:
    id: str
    #: 提交者的用户 id：任务查询与图片归属都按它判（ADR-0006 §4）。
    owner_id: int
    status: TaskStatus
    created_at: datetime
    sequence: int
    #: 任务种类（#72）：出图任务与超分任务共用这一个队列与 worker（ADR-0008 决定 5）。
    kind: TaskKind = TaskKind.NORMAL
    # 以下是**生成任务**的参数；超分任务没有请求体（它只有一个源图 id），全部为 None。
    request: GenerateRequest | None = None
    model: ModelChoice | None = None
    sampling: SamplerDefaults | None = None
    seed: int = 0
    width: int = 0
    height: int = 0
    # 真正进工作流的正/负提示词：普通模式是改写产物，负向词里含服务端强制负向词（#7）。
    # 两者都不回填 `request`：L1 只对用户原文负责，改写产物不二次送审（docs/moderation.md §7）。
    positive: str = ""
    negative: str = ""
    #: 超分任务的源图 id；生成任务为 None。
    source_image_id: int | None = None
    # 页面只读展示的那一份（不含强制负向词）；高级模式为 None（没有改写这回事）。
    rewritten: RewrittenPrompts | None = None
    #: ComfyUI 给的执行号；拿到之前失败（提交就炸）时为 None，清理也就没有 history 可删。
    prompt_id: str | None = None
    #: `/history` 里的图片描述，用来精确删除 ComfyUI 侧的输出文件（#10）。
    comfy_files: list[ArtifactRef] = field(default_factory=list)
    started_at: datetime | None = None
    finished_at: datetime | None = None
    images: list[ImageRecord] = field(default_factory=list)
    error: ApiError | None = None
    degraded: bool = False

    @property
    def count(self) -> int:
        """这个任务会产出几张图：超分恒为 1（源图 1:0..1 产物，ADR-0008 决定 3）。"""

        return 1 if self.request is None else self.request.count

    def estimated_seconds(self, per_unit_s: int) -> int:
        """粗估这个任务要跑多久（#8 的报价口径）。

        `per_unit_s` 由调用方按**任务种类**给：出图是每张的秒数，超分是"一次超分"的秒数。
        超分一次只有一张，若也按"图数 × 每张"算就会把它当成出图任务报时（ADR-0008 后果）。
        """

        if self.kind is TaskKind.UPSCALE:
            return max(1, per_unit_s)
        return max(1, int(round(self.count * per_unit_s)))

    def remaining_seconds(self, now: datetime, per_unit_s: int) -> int:
        """还要多久：已经开始跑的按已用时扣减，还没开始的整份估算。

        估算被跑穿（冷启动、更重的参数）时返回 0——意思是"按估算早该好了"，不是"立刻完成"；
        页面不会把这个 0 当成"约 0 秒"报出去（见 `static/js/queue.js`）。
        """

        estimate = self.estimated_seconds(per_unit_s)
        if self.started_at is None:
            return estimate
        return int(max(0.0, estimate - (now - self.started_at).total_seconds()))


@dataclass(frozen=True, slots=True)
class UpscaleSubmission:
    """一次超分请求的结果：要么排进了一个任务，要么直接指向已有产物（ADR-0008 决定 3）。

    两者恰好只有一个非空：`task` 非空 = 新排（或复用在飞的）任务；`image_id` 非空 = 之前
    已经超分过，直接返回那个产物 id，不重复跑。
    """

    task: Task | None
    image_id: int | None


class TaskService:
    def __init__(
        self,
        settings: Settings,
        comfy: ComfyClient,
        library: ImageLibrary,
        catalogue: ModelCatalogue,
        text_gate: TextGate,
        rewriter: LlmRewriter | None = None,
    ) -> None:
        self._settings = settings
        self._comfy = comfy
        self._library = library
        self._catalogue = catalogue
        self._text_gate = text_gate
        self._rewriter = rewriter
        self._artifacts = ComfyArtifacts(settings.comfy_output_dir, comfy)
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
    @property
    def rewrite_configured(self) -> bool:
        """普通模式改写这一路装好了没有（没配 key 时 false，健康检查把它报出去）。"""

        return self._rewriter is not None

    def submit(self, request: GenerateRequest, *, owner_id: int) -> Task:
        # L1 先跑：提示词一旦命中，连"换个模型名/分辨率再试"这条路也不该改变结论。
        decision = self._screen_text(request)
        choice = self._resolve_model(request.model)
        width, height = self._resolve_size(choice, request)
        sampling = self._resolve_sampling(choice, request)
        # 队列满要"立刻拒"（#8）：先在锁外探一次，别让一次注定被拒的提交先花掉一次云端改写。
        # 不探就会出现比多花钱更糟的事——改写不可用时用户拿到的是 504 `E_LLM_TIMEOUT`，
        # 而不是真正的原因 429。探针只读，说了算的仍是入队那把锁里的判定。
        self._reject_when_full()
        prompts = self._prepare_prompts(request, choice)
        seed = request.seed if request.seed is not None else secrets.randbelow(_MAX_RANDOM_SEED + 1)
        with self._lock:
            # 探针之后队列还可能被别人填满：入队前在同一把锁里再判一次（最终结论只有这一处）。
            self._reject_when_full_unlocked()
            self._sequence += 1
            task = Task(
                id=uuid.uuid4().hex,
                owner_id=owner_id,
                request=request,
                status=TaskStatus.QUEUED,
                created_at=datetime.now(UTC),
                sequence=self._sequence,
                model=choice,
                sampling=sampling,
                seed=seed,
                width=width,
                height=height,
                positive=prompts.positive,
                negative=prompts.negative,
                rewritten=prompts.rewritten,
                degraded=decision.degraded,
            )
            self._tasks[task.id] = task
            # 入队与编号在同一把锁里完成：否则两个并发提交可能以相反顺序进队，
            # 按 `sequence` 算出的排队位置就会和 worker 实际取任务的顺序对不上。
            self._queue.put(task.id)
        if decision.degraded:
            # 任务已建，日志里能带上 task_id：降级是"这个任务"的属性，不是全局状态。
            # key 失效（auth_error）是配置错误而不是"云端抽风" → ERROR，别淹没在 warning 里。
            log = logger.error if decision.degraded_reason == REASON_AUTH else logger.warning
            log(
                "l1 degraded task=%s reason=%s prompt_fp=%s%s",
                task.id,
                decision.degraded_reason,
                prompt_fingerprint(request.prompt),
                _negative_fingerprint_suffix(request.negative_prompt or ""),
            )
        logger.info(
            "task queued id=%s mode=%s model=%s size=%dx%d count=%d seed=%d "
            "steps=%d sampler=%s/%s prompt_fp=%s",
            task.id,
            request.mode.value,
            choice.name,
            width,
            height,
            request.count,
            seed,
            sampling.steps,
            sampling.sampler_name,
            sampling.scheduler,
            prompt_fingerprint(request.prompt),
        )
        if prompts.rewritten is not None:
            # 只记模板与指纹：改写产物的原文既不进日志，也不进响应之外的任何地方。
            logger.info(
                "rewrite ok task=%s template=%s prompt_fp=%s",
                task.id,
                choice.type.prompt_template,
                prompt_fingerprint(request.prompt),
            )
        return task

    def submit_upscale(self, image_id: int, *, owner_id: int) -> UpscaleSubmission:
        """把一次 4 倍超分排进**同一个**队列（#72，ADR-0008 决定 5）。

        三种"不需要新任务"的情形在这里就收敛掉，一个任务都不建：

        1. 源图不可超分（别人的 / 不存在 / 过期 / 产物本身）——由
           `ImageLibrary.get_upscale_source()` 抛对应异常，路由翻译成 404 / 410 / 400；
        2. 已经有产物——直接返回那个产物 id，不重复占 10s 队列（ADR-0008 决定 3）；
        3. 同一张源图的超分任务**还在跑**——返回那个任务，用户照样拿得到 `task_id` 去轮询，
           但 ComfyUI 只跑一次。唯一索引兜住落库那一步，这一层只是省掉一次白跑的提交。

        不在这里上传、不在这里读文件：上传与超分都在 worker 里（和出图一样按提交顺序跑），
        提交响应只回答"排上了没有 / 产物在哪"。冻结账号由 `ActiveAccountDep` 在路由层挡下。
        """

        source = self._library.get_upscale_source(image_id, owner_id)
        if source.product_id is not None:
            logger.info("upscale reused image=%d product=%d", image_id, source.product_id)
            return UpscaleSubmission(task=None, image_id=source.product_id)
        with self._lock:
            running = self._ongoing_upscale_unlocked(image_id)
            if running is not None:
                logger.info("upscale already queued image=%d task=%s", image_id, running.id)
                return UpscaleSubmission(task=running, image_id=None)
            # 与出图同一条 429 口径：队列满时立刻拒，不建任务（#8）。
            # 先判"同一张源图已经在跑"再判队列满：重复点同一张图时，用户要的是那个任务号，
            # 不是一条 429（它并没有多占队列位）。
            self._reject_when_full_unlocked()
            self._sequence += 1
            task = Task(
                id=uuid.uuid4().hex,
                owner_id=owner_id,
                status=TaskStatus.QUEUED,
                created_at=datetime.now(UTC),
                sequence=self._sequence,
                kind=TaskKind.UPSCALE,
                source_image_id=source.id,
                width=source.width,
                height=source.height,
            )
            self._tasks[task.id] = task
            self._queue.put(task.id)
        logger.info(
            "upscale queued id=%s image=%d size=%dx%d",
            task.id,
            source.id,
            source.width,
            source.height,
        )
        return UpscaleSubmission(task=task, image_id=None)

    def _ongoing_upscale_unlocked(self, image_id: int) -> Task | None:
        """调用方已持锁时用：同一张源图还有排队 / 在跑的超分任务吗。"""

        for other in self._tasks.values():
            if (
                other.kind is TaskKind.UPSCALE
                and other.source_image_id == image_id
                and other.status in _ONGOING
            ):
                return other
        return None

    def _reject_when_full(self) -> None:
        """锁外只读探针：满队列时连改写都不发起（#8 的 429 优先于 #7 的 504）。"""

        with self._lock:
            self._reject_when_full_unlocked()

    def _reject_when_full_unlocked(self) -> None:
        """调用方已持锁时用。队列满 → 立刻 `E_QUEUE_FULL`，不入队（#8）。"""

        waiting = self._count_unlocked(TaskStatus.QUEUED)
        if waiting < self._settings.queue_max:
            return
        logger.warning(
            "queue full queue_max=%d waiting=%d",
            self._settings.queue_max,
            waiting,
        )
        raise ApiError(
            ErrorCode.E_QUEUE_FULL,
            detail={"queue_max": self._settings.queue_max, "waiting": waiting},
        )

    def _prepare_prompts(self, request: GenerateRequest, choice: ModelChoice) -> FinalPrompts:
        """算出真正进工作流的提示词，外加页面只读展示的那一份（#7）。

        - 高级模式：用户自己写的就是最终的（只追加强制负向词），没有改写结果可展示；
        - 普通模式：改写产物接上该类型的写法模板，再追加强制负向词。
          展示的那一份**不含**强制负向词（AC：用户既看不到也覆盖不掉）。
        """

        if request.mode is not GenerateMode.NORMAL:
            return direct_prompts(request.prompt, request.negative_prompt or "")
        template = template_for(choice.type.prompt_template)
        answer = self._rewrite(request, choice, template=template)
        return rewritten_prompts(
            template, answer, user_negative=request.negative_prompt or ""
        )

    def _rewrite(
        self, request: GenerateRequest, choice: ModelChoice, *, template: PromptTemplate
    ) -> RewriteAnswer:
        rewriter = self._rewriter
        if rewriter is None:
            # 没配 key = 普通模式不可用。**绝不退回用户原文**：那会让"改写没跑"变成沉默的默认行为。
            raise ApiError(
                ErrorCode.E_LLM_TIMEOUT,
                "提示词服务未配置：普通模式无法改写，请改用高级模式或配置 DRAWRTAI_PROMPT_KEY",
                detail={"reason": REASON_UNCONFIGURED},
            )
        try:
            return rewriter.rewrite(
                request.prompt,
                template=template,
                paint_style=choice.model.paint_style,
            )
        except RewriteUnavailable as exc:
            # 只记原因码与指纹：提示词原文永不进日志（AGENTS.md §5）。
            logger.warning(
                "rewrite failed reason=%s prompt_fp=%s",
                exc.reason,
                prompt_fingerprint(request.prompt),
            )
            raise ApiError(
                ErrorCode.E_LLM_TIMEOUT,
                "提示词改写失败（超时或被服务拒绝），请重试或改用高级模式",
                detail={"reason": exc.reason},
            ) from exc

    def _resolve_model(self, name: str | None) -> ModelChoice:
        try:
            return self._catalogue.resolve(name)
        except UnknownModelError as exc:
            raise ApiError(ErrorCode.E_BAD_REQUEST, str(exc)) from exc

    def _resolve_size(self, choice: ModelChoice, request: GenerateRequest) -> tuple[int, int]:
        width, height = request.width, request.height
        if width is None and height is None:
            default = choice.default_resolution
            return default.width, default.height
        if width is None or height is None:
            raise ApiError(ErrorCode.E_BAD_REQUEST, "width 与 height 必须同时提供，或同时留空")
        if request.mode is GenerateMode.ADVANCED:
            # 高级模式允许非标准构图：只守 latent 网格与 pydantic 已卡的 64–1536。
            if width % 8 or height % 8:
                raise ApiError(
                    ErrorCode.E_BAD_REQUEST,
                    f"自定义分辨率 {width}×{height} 的两条边都必须是 8 的倍数",
                )
            return width, height
        allowed = choice.resolutions
        if not any(item.width == width and item.height == height for item in allowed):
            options = "、".join(f"{item.width}×{item.height}" for item in allowed)
            raise ApiError(
                ErrorCode.E_BAD_REQUEST,
                f"分辨率 {width}×{height} 不在模型 {choice.name} 的白名单里（可选：{options}）",
            )
        return width, height

    def _resolve_sampling(
        self, choice: ModelChoice, request: GenerateRequest
    ) -> SamplerDefaults:
        """普通模式拒绝高级字段（不静默忽略）；高级模式在清单默认值上逐项覆盖。"""

        if request.mode is not GenerateMode.ADVANCED:
            provided = [
                name for name in _ADVANCED_ONLY_PARAMS if getattr(request, name) is not None
            ]
            if provided:
                raise ApiError(
                    ErrorCode.E_BAD_REQUEST,
                    "普通模式不支持高级参数："
                    + "、".join(provided)
                    + "（请切换到高级模式）",
                )
            return choice.model.defaults

        overrides: dict[str, Any] = {}
        if request.steps is not None:
            overrides["steps"] = request.steps
        if request.cfg is not None:
            overrides["cfg"] = request.cfg
        if request.denoise is not None:
            overrides["denoise"] = request.denoise
        for field_name, label, allowed in (
            ("sampler_name", "采样器", SAMPLER_SET),
            ("scheduler", "调度器", SCHEDULER_SET),
        ):
            value = getattr(request, field_name)
            if value is None:
                continue
            if value not in allowed:
                raise ApiError(
                    ErrorCode.E_BAD_REQUEST,
                    f"未知{label} {value}（可选：{'、'.join(sorted(allowed))}）",
                )
            overrides[field_name] = value
        merged = {**choice.model.defaults.model_dump(), **overrides}
        return SamplerDefaults(**merged)

    def _screen_text(self, request: GenerateRequest) -> GateDecision:
        """L1 文本闸：命中即拒（任务根本不建），云端复核不可用则只记录降级结论。

        被拦截时抛 `ApiError`，调用方不会建任务；`degraded` 由调用方落到任务上并写日志。
        """

        # 本地规则只看 positive；negative 只作为云端复核的第二段一起送审（#27）。
        decision = self._text_gate.review(
            request.prompt, negative=request.negative_prompt or ""
        )
        if decision.blocked:
            # 只记规则 id 与类别：命中的原文片段与词条本身永不进日志（AGENTS.md §5）。
            # 两个提示词各记自己的指纹——云端按正负组合判违规时，光有正面的指纹指认不了整段输入。
            logger.warning(
                "l1 blocked rules=%s categories=%s prompt_fp=%s%s",
                ",".join(decision.rules) or "-",
                ",".join(category.value for category in decision.categories) or "-",
                prompt_fingerprint(request.prompt),
                _negative_fingerprint_suffix(request.negative_prompt or ""),
            )
            raise ApiError(
                ErrorCode.E_BLOCKED_TEXT,
                f"输入内容未通过文本审核（{describe_categories(decision.categories)}）",
                detail={
                    "categories": [category.value for category in decision.categories],
                    "rules": list(decision.rules),
                },
            )
        return decision

    def get(self, task_id: str) -> Task | None:
        with self._lock:
            return self._tasks.get(task_id)

    def queue_status(self, task: Task) -> QueuePosition:
        """排队位置与预计等待。语义见 `docs/api.md` §2.1：

        - 位置只数**排队中**的任务（正在生成的那个不算"前方"）；
        - 等待是"还要等多久"：排队 → 轮到自己开始；生成中 → 这张出图；终态 → 0。

        每个任务按**它自己的种类**估时（#72）：超分约 10s，出图是每张 15s。混在同一个队列里
        却用同一个口径，会把 10s 的超分报成 15s×N 的出图任务（ADR-0008 后果）。
        """

        with self._lock:
            now = datetime.now(UTC)
            if task.status is TaskStatus.GENERATING:
                return QueuePosition(0, task.remaining_seconds(now, self._per_unit_s(task)))
            if task.status not in _ONGOING:
                return QueuePosition(0, 0)
            ahead = [
                other
                for other in self._tasks.values()
                if other.sequence < task.sequence and other.status in _ONGOING
            ]
            position = sum(1 for other in ahead if other.status is TaskStatus.QUEUED)
            wait = sum(other.remaining_seconds(now, self._per_unit_s(other)) for other in ahead)
            return QueuePosition(position, wait)

    def _per_unit_s(self, task: Task) -> int:
        """这个任务"一个单位"的估时秒数：超分一次，出图一张。"""

        if task.kind is TaskKind.UPSCALE:
            return self._settings.wait_per_upscale_s
        return self._settings.wait_per_image_s

    def _count_unlocked(self, status: TaskStatus) -> int:
        """调用方已经持有 `self._lock` 时用；`_count()` 只是它的加锁外壳。"""

        return sum(1 for task in self._tasks.values() if task.status is status)

    def _count(self, status: TaskStatus) -> int:
        with self._lock:
            return self._count_unlocked(status)

    def waiting_count(self) -> int:
        return self._count(TaskStatus.QUEUED)

    def running_count(self) -> int:
        return self._count(TaskStatus.GENERATING)

    # ---- worker -----------------------------------------------------------
    def _worker_loop(self) -> None:
        while True:
            task_id = self._queue.get()
            try:
                if task_id is None:
                    return
                task = self.get(task_id)
                if task is not None:
                    try:
                        self._execute(task)
                    finally:
                        # 清理排在终态之后：用户先拿到结果，删残渣失败也影响不到交付（#10）。
                        self._cleanup_artifacts(task)
            except Exception:  # noqa: BLE001 - worker 绝不能被单个任务打死
                logger.exception("worker crashed on task %s", task_id)
            finally:
                self._queue.task_done()

    def _cleanup_artifacts(self, task: Task) -> None:
        """删掉这个任务在 ComfyUI 侧的产物；失败只留 warning，绝不向上抛（#10）。"""

        try:
            report = self._artifacts.cleanup(
                task.prompt_id,
                prefix=task_prefix(task.id),
                files=task.comfy_files,
            )
        except Exception:  # noqa: BLE001 - 清理是附赠动作，不能连累任务结算
            logger.exception("comfy cleanup crashed task=%s", task.id)
            return

        if report.degraded:
            logger.warning(
                "comfy cleanup degraded task=%s prompt_id=%s files_failed=%d history_failed=%s",
                task.id,
                report.prompt_id,
                report.files_failed,
                report.history_failed,
            )
            return
        logger.info(
            "comfy cleanup task=%s prompt_id=%s files_removed=%d output_dir_unset=%s history=%s",
            task.id,
            report.prompt_id,
            report.files_removed,
            report.output_dir_unset,
            report.history_deleted,
        )

    def _execute(self, task: Task) -> None:
        self._set_status(task, TaskStatus.GENERATING)
        try:
            # ADR-0008 决定 6 / ADR-0002 2026-12-13 修订：**超分必须在判定解析之前分流**。
            # 超分模板里没有 Nudenet 节点，走下面那条路会被"判定缺失 = 拒绝"误杀。
            if task.kind is TaskKind.UPSCALE:
                self._execute_upscale(task)
            else:
                self._execute_generation(task)
        except (ComfyFailure, WorkflowTemplateError) as exc:
            self._fail(task, self._to_api_error(exc))
        except ReviewUnavailable as exc:
            # 判定拿不到就拒绝（ADR-0002 决定 6）：不下载、不放行、不猜像素。
            self._fail(task, ApiError(ErrorCode.E_REVIEW_DOWN, detail=exc.detail))
        except ImageGone as exc:
            # 源图在排队期间过期 / 原件被清理：超分的输入已经读不到了（#72 AC：源图过期 410）。
            self._fail(
                task,
                ApiError(ErrorCode.E_IMAGE_GONE, "源图已过期或不可用，无法超分", detail=str(exc)),
            )
        except ImageNotFound as exc:
            # 排队期间被用户删掉了：超分已经没有源图，按"没有这张图"结清任务。
            self._fail(
                task,
                ApiError(ErrorCode.E_NOT_FOUND, "源图已不存在，无法超分", detail=str(exc)),
            )
        except ApiError as exc:
            self._fail(task, exc)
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

    def _execute_generation(self, task: Task) -> None:
        choice = task.model
        sampling = task.sampling
        request = task.request
        # 不变量：只有出图任务会走到这里，它们在 `submit()` 里一定带齐这三项。
        assert choice is not None and sampling is not None and request is not None
        logger.info(
            "task started id=%s model=%s prompt_fp=%s",
            task.id,
            choice.name,
            prompt_fingerprint(request.prompt),
        )
        workflow = build_workflow(
            self._settings.workflow_dir / TEMPLATE_NAMES[choice.workflow],
            positive=task.positive,
            negative=task.negative,
            filename_prefix=task_prefix(task.id),
            model=choice.model,
            sampler=sampling,
            width=task.width,
            height=task.height,
            count=request.count,
            seed=task.seed,
        )
        prompt_id = self._comfy.submit(workflow, client_id=task.id)
        task.prompt_id = prompt_id
        entry = self._wait_for_history(prompt_id)
        records = self._collect_images(task, workflow, entry)
        blocked_count = sum(1 for record in records if record.id is None)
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

    def _execute_upscale(self, task: Task) -> None:
        """4 倍超分：把源图推给 ComfyUI → 跑超分模板 → 产物落成一张新图（ADR-0008）。

        整条链路**不经过审核判读**：输入是已经过 L2 的源图，RealESRGAN 只放大、不补语义，
        派生图继承源图的结论，追溯链留在 `image.parent_image_id`（ADR-0008 决定 6）。
        """

        source_id = task.source_image_id
        assert source_id is not None
        logger.info("upscale started id=%s image=%d", task.id, source_id)
        # 读原件时的过期 / 缺失检查在 `read_original` 里：排队期间源图可能已经过期。
        original = self._library.read_original(source_id, task.owner_id)
        # 固定文件名 + 覆盖：每张源图在 ComfyUI 的 input 目录里最多留一个文件（ADR-0008 决定 1）。
        image_name = self._comfy.upload_image(
            original, filename=upscale_upload_name(source_id)
        )
        workflow = build_upscale_workflow(
            self._settings.workflow_dir / UPSCALE_TEMPLATE_NAME,
            image_name=image_name,
            filename_prefix=task_prefix(task.id),
        )
        prompt_id = self._comfy.submit(workflow, client_id=task.id)
        task.prompt_id = prompt_id
        entry = self._wait_for_history(prompt_id)
        product_id = self._collect_upscale(task, workflow, entry)
        with self._lock:
            task.images = [ImageRecord(ordinal=0, id=product_id, upscalable=False)]
            task.status = TaskStatus.COMPLETED
            task.finished_at = datetime.now(UTC)
        logger.info(
            "upscale done id=%s prompt_id=%s image=%d product=%d",
            task.id,
            prompt_id,
            source_id,
            product_id,
        )

    def _wait_for_history(self, prompt_id: str) -> dict[str, Any]:
        return wait_for_result(
            self._comfy,
            prompt_id,
            timeout_s=self._settings.comfy_poll_timeout_s,
            interval_s=self._settings.poll_interval_s,
        )

    def _collect_images(
        self, task: Task, workflow: dict[str, Any], entry: dict[str, Any]
    ) -> list[ImageRecord]:
        """先判读 L2 再落盘：命中的图一次都不下载，拿不到判定就一张都不落（§6、ADR-0002）。

        通过审核的图先全部取回字节，再一次性入库落盘（#48）：中途失败不会留下"半批"的行与文件。
        """

        image_specs = _output_images(workflow, entry)
        if not image_specs:
            raise ComfyFailure("bad_response", "/history 里没有可用的图片输出")
        # 在判读之前记下来：即使 verdict 坏了（任务失败）、或者整批命中，ComfyUI 侧都写过文件。
        task.comfy_files = [
            ArtifactRef(
                filename=str(spec.get("filename") or ""),
                subfolder=str(spec.get("subfolder") or ""),
            )
            for spec in image_specs
            if spec.get("filename")
        ]
        verdicts = parse_verdicts(workflow, entry, expected_count=len(image_specs))

        ordinals: list[int] = []
        pending: list[tuple[ImageMetadata, bytes]] = []
        for spec, verdict in zip(image_specs, verdicts, strict=True):
            ordinals.append(verdict.index)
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
                continue
            pending.append((_image_metadata(task, verdict.index), self._comfy.fetch_image(spec)))

        # 行与文件一起写：`store_batch` 要么全成功，要么回滚行并删掉已写的文件。
        stored = self._library.store_batch(pending)
        ids = {image.ordinal: image.id for image in stored}
        # 命中图不在 ids 里 → id=None，正是"没有行、没有 id"这一件事。
        return [ImageRecord(ordinal=ordinal, id=ids.get(ordinal)) for ordinal in ordinals]

    def _collect_upscale(
        self, task: Task, workflow: dict[str, Any], entry: dict[str, Any]
    ) -> int:
        """取回超分产物并落库，返回产物图片 id（#72）。

        **这里刻意不调用 `parse_verdicts`**（AC：有测试证明没有调用判定解析）：超分模板里
        没有 `ApplyNudenet` 节点，派生图继承源图的审核结论，追溯靠 `image.parent_image_id`
        （ADR-0008 决定 6）。若哪天换成生成式放大（会补内容、改语义），这条要重新评估。
        """

        source_id = task.source_image_id
        assert source_id is not None
        image_specs = _output_images(workflow, entry)
        if len(image_specs) != 1:
            raise ComfyFailure(
                "bad_response", f"一次超分应当只有一张产物，实际 {len(image_specs)} 张"
            )
        spec = image_specs[0]
        if spec.get("filename"):
            # 与出图一样先记下来：ComfyUI 侧写过文件，清理时要按精确描述删掉（#10）。
            task.comfy_files = [
                ArtifactRef(
                    filename=str(spec.get("filename")),
                    subfolder=str(spec.get("subfolder") or ""),
                )
            ]
        data = self._comfy.fetch_image(spec)
        # 已有产物时 `store_upscale` 返回那个 id（唯一索引兜底），不会多一张行、多一个文件。
        return self._library.store_upscale(
            source_id, task.owner_id, task_id=task.id, data=data
        )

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


def _negative_fingerprint_suffix(negative_prompt: str) -> str:
    """有负面提示词时补一个自己的指纹；没有就不占日志位。"""

    return f" negative_fp={prompt_fingerprint(negative_prompt)}" if negative_prompt else ""


def _visible_prompts(task: Task) -> tuple[str, str]:
    """写进图片元数据的那一份正/负提示词。

    普通模式用改写产物（页面看到的就是它），高级模式用用户原文；两者都**不含**服务端
    强制负向词——那七个词只在生成时拼，落库就会从图片详情里泄露（ADR-0006 §8）。
    """

    request = task.request
    assert request is not None  # 只有出图任务会写图片元数据；超分产物的元数据抄源图。
    if task.rewritten is not None:
        return task.rewritten.positive, task.rewritten.negative
    return request.prompt, request.negative_prompt or ""


def _image_metadata(task: Task, ordinal: int) -> ImageMetadata:
    """一张通过审核的图的完整生成参数（`image` 表的列）。"""

    request = task.request
    model = task.model
    sampling = task.sampling
    assert request is not None and model is not None and sampling is not None
    positive, negative = _visible_prompts(task)
    # `model` 是 VARCHAR(64)、`model_name` 是 VARCHAR(120)；清单目前只有一个 name 字段，
    # 当前最长 22 字符。清单将来放宽名字长度时要同时处理列宽（#52 做详情时一起看）。
    return ImageMetadata(
        owner_id=task.owner_id,
        task_id=task.id,
        ordinal=ordinal,
        model=model.name,
        model_name=model.name,
        positive_prompt=positive,
        negative_prompt=negative,
        steps=sampling.steps,
        cfg=sampling.cfg,
        sampler=sampling.sampler_name,
        scheduler=sampling.scheduler,
        denoise=sampling.denoise,
        seed=task.seed,
        width=task.width,
        height=task.height,
        mode=request.mode.value,
    )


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

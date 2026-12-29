"""进程内运行时：把配置、模型清单、ComfyUI 客户端与任务服务装在一起。

路由只通过 `request.app.state.runtime` 拿它，不自己 new 服务，便于测试整体替换。
"""

from __future__ import annotations

from datetime import timedelta

from app.core.config import Settings
from app.core.logging import setup_logging
from app.db.engine import Database
from app.services.accounts import Accounts
from app.services.admin import AdminDirectory
from app.services.assets import AssetLibrary
from app.services.comfy import ComfyClient
from app.services.images import ImageLibrary, ImageStore
from app.services.lexicon import LexiconService
from app.services.messages import Messages
from app.services.model_catalogue import ManifestError, load_catalogue
from app.services.prompt import build_rewriter
from app.services.publication import PublicationReview
from app.services.queue import TaskService
from app.services.rag_factory import build_retrieval_service
from app.services.submissions import SubmissionService
from app.services.text_gate import BlocklistError, TextReviewer, build_text_gate
from app.services.workflow import (
    TEMPLATE_NAMES,
    UPSCALE_TEMPLATE_NAME,
    WorkflowTemplateError,
    validate_template,
    validate_upscale_template,
)
from app.services.works import Works


class Runtime:
    def __init__(self, settings: Settings, *, reviewer: TextReviewer | None = None) -> None:
        self.settings = settings
        try:
            self.models = load_catalogue(settings.model_manifest_path)
        except ManifestError as exc:
            raise RuntimeError(f"模型清单不可用，服务拒绝启动：{exc}") from exc
        try:
            # 词表不可用 / 规则集为空 = 部署配置错误：拒绝启动，绝不带着"什么都不判"的闸门跑。
            self.text_gate = build_text_gate(settings, reviewer=reviewer)
        except BlocklistError as exc:
            raise RuntimeError(f"文本规则不可用，服务拒绝启动：{exc}") from exc
        self.comfy = ComfyClient(
            settings.comfy_base_url,
            request_timeout_s=settings.comfy_request_timeout_s,
            probe_timeout_s=settings.comfy_probe_timeout_s,
        )
        # v0.2：数据库句柄。构造不连接；`start()` 里才校验"连得上 + 表在"（ADR-0006 §1）。
        self.db = Database(settings)
        # v0.2 图片文件（#48）：按 id 拼路径，转码 / 删除 / 清理都从这里走。
        self.images = ImageStore(settings)
        # v0.2 图片归属与生命周期（#48、#49）：`image` 表 + 按 id 取图 + 保留期清理。
        self.image_library = ImageLibrary(
            self.db,
            self.images,
            settings.clock,
            retention=timedelta(days=settings.image_retention_days),
            cleanup_interval_s=settings.image_cleanup_interval_s,
        )
        # v0.3 资产（#71）：把自产图标记成"可再次使用"，豁免保留期。归属判据复用图片服务。
        self.assets = AssetLibrary(
            self.db,
            settings.clock,
            self.image_library,
            max_assets=settings.asset_max,
        )
        # v0.3 投稿（#73）：从资产进待审；L1 与审阅副本都走这里。
        self.submissions = SubmissionService(
            self.db,
            settings.clock,
            self.image_library,
            self.images,
            self.text_gate,
            max_pending=settings.submit_pending_max,
            max_approved=settings.submit_approved_max,
            max_attempts=settings.submit_attempt_max,
            history_max=settings.submit_history_max,
        )
        # v0.3 发布审批（#74）：管理员看待审、通过 / 拒绝；通过后写作品行与公开副本。
        self.publication = PublicationReview(self.db, settings.clock, self.images)
        # v0.3 作品墙（#74 / #75）：公开列表、详情、作品自己的图片副本；作者 / 管理员下架。
        self.works = Works(self.db, self.images, settings.clock)
        # v0.2 账号与会话（#47）。同样在 `start()` 才起清理线程；注销时由它清图片。
        self.accounts = Accounts(
            self.db,
            settings.clock,
            bcrypt_rounds=settings.bcrypt_rounds,
            cleanup_interval_s=settings.session_cleanup_interval_s,
            images=self.image_library,
        )
        # v0.2 管理端（#51）：用户列表与冻结/解冻。和 accounts 共用 db 与时钟。
        self.admin = AdminDirectory(self.db, settings.clock)
        # v0.4 词库（#105）：运行时真源与管理员 CRUD；公开读走同一个服务。
        self.lexicon = LexiconService(self.db, settings.clock, self.text_gate)
        # v0.4 检索层（#106）：embedding + LanceDB 索引；故障只退关键词，不阻塞生成。
        self.retrieval = build_retrieval_service(self.lexicon, settings)
        self.lexicon.bind_index_listener(self.retrieval)
        # v0.2 消息（#53，ADR-0006 §7）：读冻结 / 解冻通知、未读数、打开即全部标已读。
        self.messages = Messages(self.db, settings.clock)
        self.tasks = TaskService(
            settings,
            self.comfy,
            self.image_library,
            self.models,
            self.text_gate,
            # 没配 DRAWRTAI_PROMPT_KEY 时是 None：普通模式会明确 504，而不是偷偷退回原文（#7）。
            # v0.4 RAG 注入（#107）：普通模式改写前用检索层取参考词条；开关在 build_rewriter 里。
            rewriter=build_rewriter(settings, retriever=self.retrieval),
        )

    def start(self) -> None:
        setup_logging()
        # 数据库先于一切后台线程：缺库/缺表时立刻拒绝启动，不启动 worker 与清理线程。
        self.db.start()
        # 作品副本清点先于 worker：审阅副本 / 作品副本都是启动时收无主文件，不是运行期竞态。
        self.works.sweep_orphans()
        # 图片清理线程第一件事是清无主文件：必须在 worker 开始写文件之前跑完。
        self.image_library.start()
        self.accounts.start()
        # 检索索引的启动校验在这里排后台重建，不阻塞启动（#106）。
        self.retrieval.start()
        self._validate_workflow_templates()
        self.tasks.start()

    def stop(self) -> None:
        self.tasks.stop()
        self.retrieval.stop()
        self.image_library.stop()
        self.accounts.stop()
        self.db.stop()

    def _validate_workflow_templates(self) -> None:
        """模板缺失/损坏/结构不符都是部署配置错误：启动时拒绝，而不是等第一次生成才报。

        清单里的**每个**模型都演练一次：模型名、专属 CLIP/VAE、采样参数写错都会在这里暴露。
        """

        for choice in self.models.choices:
            template = self.settings.workflow_dir / TEMPLATE_NAMES[choice.workflow]
            try:
                validate_template(
                    template,
                    model=choice.model,
                    sampler=choice.model.defaults,
                    width=choice.default_resolution.width,
                    height=choice.default_resolution.height,
                )
            except WorkflowTemplateError as exc:
                raise RuntimeError(f"工作流模板不可用，服务拒绝启动：{exc}") from exc
        # 超分模板（#72）与模型清单无关：它不吃模型 / 采样参数，单独验一次结构。
        # 缺了 LoadImage / 保存节点或模板被改回 PreviewImage，都在启动时拒绝（ADR-0008 决定 1）。
        try:
            validate_upscale_template(self.settings.workflow_dir / UPSCALE_TEMPLATE_NAME)
        except WorkflowTemplateError as exc:
            raise RuntimeError(f"超分模板不可用，服务拒绝启动：{exc}") from exc

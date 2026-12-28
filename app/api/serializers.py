"""把内部对象翻译成对外响应模型：URL、用户字段只在一处拼。"""

from __future__ import annotations

from typing import Literal, cast

from app.models.api import (
    AdminUserInfo,
    AssetInfo,
    ErrorInfo,
    ImageCardInfo,
    ImageDetailInfo,
    ImageInfo,
    LexiconTagInfo,
    MessageInfo,
    MessageKind,
    ReviewSubmissionInfo,
    ReviewSubmissionSummary,
    RewrittenPromptsInfo,
    SubmissionInfo,
    SubmissionStatus,
    TaskResponse,
    UserInfo,
    WorkDetailInfo,
    WorkInfo,
)
from app.models.lexicon import LexiconCategory
from app.services.accounts import Account
from app.services.admin import AdminUser
from app.services.assets import AssetItem
from app.services.images import ImageDetail, ImageSummary
from app.services.lexicon import LexiconTagItem
from app.services.messages import MessageItem
from app.services.prompt import RewrittenPrompts
from app.services.publication import ReviewSubmission
from app.services.queue import ImageRecord, QueuePosition, Task
from app.services.submissions import SubmissionItem
from app.services.works import WorkDetail, WorkSummary

#: 与 `app/db/models.py` 的 CHECK 约束同值；cast 只是告诉类型检查器"库已经校验过"。
Role = Literal["user", "admin"]
Status = Literal["active", "frozen"]
Mode = Literal["normal", "advanced"]

# 命中审核的图不返回原图 URL：展示位指向这张静态占位图（#14，GLOSSARY 的 CENSORED 占位图）。
CENSORED_IMAGE_URL = "/censored.jpg"


def rewritten_info(rewritten: RewrittenPrompts | None) -> RewrittenPromptsInfo | None:
    """改写产物 → 对外字段。None 原样透传（高级模式没有改写结果）。"""

    if rewritten is None:
        return None
    return RewrittenPromptsInfo(positive=rewritten.positive, negative=rewritten.negative)


def image_urls(image_id: int) -> tuple[str, str]:
    """取图 / 下载地址只在这里拼一次：任务响应与历史/收藏卡片共用。"""

    base = f"/api/images/{image_id}"
    return base, f"{base}/download"


def review_image_url(submission_id: int) -> str:
    """管理员审阅图地址只在这里拼一次（#74）：列表摘要与详情共用。"""

    return f"/api/admin/submissions/{submission_id}/image"


def image_info(image: ImageRecord) -> ImageInfo:
    """一张图 → 对外字段。取图地址由 id 拼；命中图没有 id，只能给占位图。"""

    if image.id is None:
        return ImageInfo(
            id=None,
            ordinal=image.ordinal,
            url=CENSORED_IMAGE_URL,
            download_url=None,
            blocked=True,
            upscalable=False,
        )
    url, download_url = image_urls(image.id)
    return ImageInfo(
        id=image.id,
        ordinal=image.ordinal,
        url=url,
        download_url=download_url,
        # #72 AC：超分产物本身没有超分入口，只有普通生成图有。
        upscalable=image.upscalable,
    )


def image_card_info(image: ImageSummary) -> ImageCardInfo:
    """历史 / 收藏列表的一张图 → 对外字段。URL 与取图端点同源，不另拼一套。"""

    url, download_url = image_urls(image.id)
    return ImageCardInfo(
        id=image.id,
        url=url,
        download_url=download_url,
        created_at=image.created_at,
        favorited=image.favorited,
        in_asset=image.in_asset,
        width=image.width,
        height=image.height,
        model_name=image.model_name,
        upscalable=image.upscalable,
    )


def asset_info(item: AssetItem) -> AssetInfo:
    """资产列表 / 加入结果的一项：卡片字段与 §3.6.3 同源，另加 `added_at`（#71）
    与 `asset_id`（#96，asset 行主键）。
    """

    url, download_url = image_urls(item.image.id)
    return AssetInfo(
        id=item.image.id,
        # #96：两套编号都要给——`id` 是图片 id，`asset_id` 是 asset 行主键（投稿用它）。
        asset_id=item.asset_id,
        url=url,
        download_url=download_url,
        created_at=item.image.created_at,
        favorited=item.image.favorited,
        in_asset=True,
        width=item.image.width,
        height=item.image.height,
        model_name=item.image.model_name,
        # #72：资产列表也是超分入口之一，判据与历史/收藏同一份（服务端按 kind 算好）。
        upscalable=item.image.upscalable,
        added_at=item.added_at,
    )


def submission_info(item: SubmissionItem) -> SubmissionInfo:
    """一条投稿 → 对外字段。`url` 复用取图端点拼法，不另拼一套（#73）。"""

    url, _ = image_urls(item.image_id)
    return SubmissionInfo(
        id=item.id,
        asset_id=item.asset_id,
        image_id=item.image_id,
        url=url,
        title=item.title,
        description=item.description,
        hide_prompt=item.hide_prompt,
        status=item.status,
        attempt_no=item.attempt_no,
        text_degraded=item.text_degraded,
        work_id=item.work_id,
        created_at=item.created_at,
        reviewed_at=item.reviewed_at,
        reason=item.reason,
    )


def review_submission_info(item: ReviewSubmission) -> ReviewSubmissionInfo:
    """管理员审阅的一条投稿 → 对外字段；审阅图 URL 只在 pending 时拼（#74）。"""

    image_url = review_image_url(item.id) if item.review_image_available else None
    return ReviewSubmissionInfo(
        id=item.id,
        status=cast(SubmissionStatus, item.status),
        author_nickname=item.author_nickname,
        title=item.title,
        description=item.description,
        hide_prompt=item.hide_prompt,
        attempt_no=item.attempt_no,
        text_degraded=item.text_degraded,
        image_url=image_url,
        created_at=item.created_at,
        reviewed_at=item.reviewed_at,
        reason=item.reason,
        work_id=item.work_id,
        model=item.model,
        model_name=item.model_name,
        prompt=item.positive_prompt,
        negative_prompt=item.negative_prompt,
        steps=item.steps,
        cfg=item.cfg,
        sampler=item.sampler,
        scheduler=item.scheduler,
        denoise=item.denoise,
        seed=item.seed,
        width=item.width,
        height=item.height,
        source_created_at=item.source_created_at,
    )


def review_submission_summary(item: ReviewSubmission) -> ReviewSubmissionSummary:
    """待审队列的一行：不含提示词与元数据快照，管理员点开才取详情（#74）。"""

    return ReviewSubmissionSummary(
        id=item.id,
        status=cast(SubmissionStatus, item.status),
        author_nickname=item.author_nickname,
        title=item.title,
        attempt_no=item.attempt_no,
        text_degraded=item.text_degraded,
        image_url=(
            review_image_url(item.id) if item.review_image_available else None
        ),
        created_at=item.created_at,
    )


def work_info(item: WorkSummary) -> WorkInfo:
    """作品墙的一条作品 → 对外字段；图片地址只指向作品自己的公开副本。"""

    return WorkInfo(
        id=item.id,
        title=item.title,
        author_nickname=item.author_nickname,
        image_url=f"/api/works/{item.id}/image",
        width=item.width,
        height=item.height,
        approved_at=item.approved_at,
    )


def work_detail_info(item: WorkDetail) -> WorkDetailInfo:
    """作品详情 → 对外字段。提示词原样透传：隐藏与否在写入作品时就决定了（库里是 NULL）。"""

    return WorkDetailInfo(
        id=item.id,
        title=item.title,
        description=item.description,
        author_nickname=item.author_nickname,
        hide_prompt=item.hide_prompt,
        model=item.model,
        model_name=item.model_name,
        positive_prompt=item.positive_prompt,
        negative_prompt=item.negative_prompt,
        steps=item.steps,
        cfg=item.cfg,
        sampler=item.sampler,
        scheduler=item.scheduler,
        denoise=item.denoise,
        seed=item.seed,
        width=item.width,
        height=item.height,
        source_created_at=item.source_created_at,
        approved_at=item.approved_at,
        offline_at=item.offline_at,
        offline_reason=item.offline_reason,
        offline_by_nickname=item.offline_by_nickname,
        is_owner=item.is_owner,
        image_url=f"/api/works/{item.id}/image",
    )


def image_detail_info(image: ImageDetail) -> ImageDetailInfo:
    """详情弹窗的一张图 → 对外字段。URL 与取图端点同源，不另拼一套（#52）。"""

    url, download_url = image_urls(image.id)
    return ImageDetailInfo(
        id=image.id,
        url=url,
        download_url=download_url,
        created_at=image.created_at,
        favorited=image.favorited,
        in_asset=image.in_asset,
        width=image.width,
        height=image.height,
        model=image.model,
        model_name=image.model_name,
        prompt=image.positive_prompt,
        negative_prompt=image.negative_prompt,
        steps=image.steps,
        cfg=image.cfg,
        sampler=image.sampler,
        scheduler=image.scheduler,
        denoise=image.denoise,
        seed=image.seed,
        # `mode` 受库里的 CHECK 约束，cast 只是把"已经校验过"告诉类型检查器。
        mode=cast(Mode, image.mode),
        upscalable=image.upscalable,
        upscale_image_id=image.upscale_image_id,
    )


def user_info(account: Account) -> UserInfo:
    """账号快照 → 对外字段。路由层不直接摸 ORM/服务对象。"""

    return UserInfo(
        id=account.id,
        email=account.email,
        nickname=account.nickname,
        # 两个值都受库里的 CHECK 约束，cast 只是把"已经校验过"告诉类型检查器。
        role=cast(Role, account.role),
        status=cast(Status, account.status),
        frozen_reason=account.frozen_reason,
    )


def admin_user_info(user: AdminUser) -> AdminUserInfo:
    """管理列表的一行。角色/状态受库里的 CHECK 约束，cast 只告诉类型检查器。"""

    return AdminUserInfo(
        id=user.id,
        email=user.email,
        nickname=user.nickname,
        role=cast(Role, user.role),
        status=cast(Status, user.status),
        frozen_reason=user.frozen_reason,
        frozen_at=user.frozen_at,
        created_at=user.created_at,
        last_login_at=user.last_login_at,
    )


def lexicon_tag_info(item: LexiconTagItem) -> LexiconTagInfo:
    """词条 → 对外字段；分类受库里的 CHECK 与写入校验双重约束，cast 只喂类型检查器。"""

    return LexiconTagInfo(
        id=item.id,
        category=cast(LexiconCategory, item.category),
        en=item.en,
        zh=item.zh,
        aliases_zh=item.aliases_zh,
    )


def message_info(item: MessageItem) -> MessageInfo:
    """一条消息 → 对外字段。`kind` 受库里的 CHECK 约束，cast 只告诉类型检查器。"""

    return MessageInfo(
        id=item.id,
        kind=cast(MessageKind, item.kind),
        body=item.body,
        submission_id=item.submission_id,
        work_id=item.work_id,
        created_at=item.created_at,
        read_at=item.read_at,
    )


def task_response(task: Task, queue: QueuePosition) -> TaskResponse:
    return TaskResponse(
        task_id=task.id,
        status=task.status,
        kind=task.kind,
        queue_position=queue.position,
        estimated_wait_s=queue.estimated_wait_s,
        created_at=task.created_at,
        degraded=task.degraded,
        # 与提交响应同源（同一个 Task.rewritten）：页面轮询/刷新后也拿得到改写结果（#35）。
        rewritten=rewritten_info(task.rewritten),
        # 按 (ordinal, id) 全序渲染：被拦的图 id 为 null，但它占的序号仍在（#48）。
        images=[
            image_info(image)
            for image in sorted(
                task.images,
                key=lambda record: (record.ordinal, -1 if record.id is None else record.id),
            )
        ],
        error=None
        if task.error is None
        else ErrorInfo(code=task.error.code, message=task.error.message),
    )

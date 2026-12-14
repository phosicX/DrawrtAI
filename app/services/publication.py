"""发布审批（#74）：管理员看待审投稿、通过 / 拒绝，并把通过的投稿变成作品（ADR-0007 §4–§6）。

边界：

- **管理员只看待审队列与单条待审投稿**（审阅副本 + 标题描述 + 元数据快照），没有按用户浏览
  图库的端点（ADR-0007 §5）；通过 / 拒绝之后副本就已经移走或删掉，再按 id 取详情按不存在处理。
- **通过 = 生成作品快照**：作者昵称、标题、描述、隐藏标记、元数据全部取自**投稿行**，不回头读
  `image`——所以源图后来被改、被删、过期、注销都不影响作品（ADR-0007 §7）。
- **审批面 = 公开面**：作品副本是待审副本 move 过去的同一份字节（ADR-0007 §5）；
  源副本丢了就不能通过（410），绝不凭空造一张公开图。
- **审计只写一次**：`reviewed_by` / `reviewed_at` / `reason` 在通过或拒绝时写入；之后再审批
  同一个投稿一律 400，不给覆盖审计的入口（AC：不能事后改写）。

状态机（ADR-0007 §4）：`pending → approved | rejected`，只有 `pending` 可审。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.clock import Clock
from app.core.errors import ApiError, ErrorCode
from app.db.engine import Database
from app.db.models import AppUser, Message, Submission, Work
from app.services.images import ImageGone, ImageStore
from app.services.submissions import SubmissionInvalid, SubmissionNotFound

logger = logging.getLogger("drawrtai")

#: 拒绝 / 强制下架理由的上限，与 `submission.reason` 的 `String(200)` 同值。
REASON_MAX_CHARS = 200


@dataclass(frozen=True, slots=True)
class ReviewSubmission:
    """管理员视角的一条投稿：投稿行 + 作者昵称 + 元数据快照。

    `review_image_available` 只表示"这个状态还有审阅图可看"（即 pending 且路径非空）；
    文件是否真的还在由取图端点回答。
    """

    id: int
    author_nickname: str
    status: str
    title: str
    description: str | None
    hide_prompt: bool
    attempt_no: int
    text_degraded: bool
    review_image_available: bool
    created_at: datetime
    reviewed_at: datetime | None
    reason: str | None
    work_id: int | None
    model: str
    model_name: str
    positive_prompt: str | None
    negative_prompt: str | None
    steps: int
    cfg: float
    sampler: str
    scheduler: str
    denoise: float
    seed: int
    width: int
    height: int
    source_created_at: datetime


def review_reason_problem(reason: str) -> str | None:
    """拒绝理由：去首尾空白后必须非空，且不超过库列上限。"""

    stripped = reason.strip()
    if not stripped:
        return "拒绝必须填写理由"
    if len(stripped) > REASON_MAX_CHARS:
        return f"拒绝理由不能超过 {REASON_MAX_CHARS} 个字符"
    return None


def _reviewer_nickname(session: Session, admin_id: int) -> str:
    """审批人昵称快照（#86）：管理员之后注销，作品与消息仍要能回答「谁批的」。

    账号由鉴权保证存在；这里万一取不到就**拒绝审批**，绝不往审计里写一个编出来的审批人
    （与 `_to_review` 的「不给不存在的情况编昵称」同一口径）。
    """

    admin = session.get(AppUser, admin_id)
    if admin is None:
        raise ApiError(ErrorCode.E_FORBIDDEN, "审批人账号已不存在")
    return admin.nickname


def _review_notice(reviewer: str, now: datetime, *, reason: str | None = None) -> str:
    """消息正文里「谁、何时、（为什么）」那一段；库里一律 naive UTC，正文写明 UTC。"""

    moment = now.strftime("%Y-%m-%d %H:%M")
    head = f"审批人：{reviewer}，{moment} UTC"
    return head if reason is None else f"{head}：{reason}"


class PublicationReview:
    """`submission` 的管理员侧：待审队列、审阅图、通过 / 拒绝。"""

    def __init__(self, db: Database, clock: Clock, store: ImageStore) -> None:
        self._db = db
        self._clock = clock
        self._store = store

    # ---- 读取 -------------------------------------------------------------
    def list_pending(self, *, status: str = "pending") -> list[ReviewSubmission]:
        """待审队列，**最早提交的在前**（先到先审，避免个别人一直排不上）。

        `status` 由路由的 `Literal["pending"]` 限定，这里保留参数是为了让审批队列的过滤条件
        只有一处——将来要回看某种状态时不用再开第二条查询路径。
        """

        with self._db.session_factory() as session:
            rows = list(
                session.scalars(
                    select(Submission)
                    .where(Submission.status == status)
                    .order_by(Submission.created_at.asc(), Submission.id.asc())
                ).all()
            )
            return [self._to_review(session, row) for row in rows]

    def get(self, submission_id: int) -> ReviewSubmission:
        """单条**待审**投稿；已审过 / 已撤回的按不存在处理（404，后台只服务于待审队列）。"""

        with self._db.session_factory() as session:
            row = session.get(Submission, submission_id)
            if row is None or row.status != "pending":
                raise SubmissionNotFound(str(submission_id))
            return self._to_review(session, row)

    def read_review_image(self, submission_id: int) -> bytes:
        """仅 `pending` 的审阅副本；其余状态按不存在处理（404，不泄露审阅图去向）。"""

        with self._db.session_factory() as session:
            row = session.get(Submission, submission_id)
            if row is None or row.status != "pending" or not row.review_image_path:
                raise SubmissionNotFound(str(submission_id))
        try:
            return self._store.review_copy_path(submission_id).read_bytes()
        except FileNotFoundError as exc:
            raise SubmissionNotFound(str(submission_id)) from exc

    # ---- 审批动作 ---------------------------------------------------------
    def approve(self, submission_id: int, admin_id: int) -> ReviewSubmission:
        """通过：生成作品快照 + 把审阅副本 move 到作品目录 + 写一条 `work_review` 消息。"""

        now = self._clock.now()
        with self._db.session_factory() as session:
            row = self._pending_for_review(session, submission_id, admin_id)
            author = session.get(AppUser, row.owner_id)
            if author is None:  # 外键级联保证 pending 的投稿一定有作者；防御一下。
                raise SubmissionNotFound(str(submission_id))
            reviewer = _reviewer_nickname(session, admin_id)

            work = Work(
                submission_id=row.id,
                owner_id=row.owner_id,
                author_nickname=author.nickname,
                title=row.title,
                description=row.description,
                hide_prompt=row.hide_prompt,
                model=row.model,
                model_name=row.model_name,
                positive_prompt=row.positive_prompt,
                negative_prompt=row.negative_prompt,
                steps=row.steps,
                cfg=row.cfg,
                sampler=row.sampler,
                scheduler=row.scheduler,
                denoise=row.denoise,
                seed=row.seed,
                width=row.width,
                height=row.height,
                source_created_at=row.source_created_at,
                image_path="",
                approved_at=now,
                reviewed_by_nickname=reviewer,
            )
            session.add(work)
            session.flush()  # 先拿 work.id：作品路径要用它

            try:
                path = self._store.move_review_copy_to_work(row.id, work.id)
            except ImageGone:
                session.rollback()
                raise

            work.image_path = str(path)
            row.status = "approved"
            row.reviewed_by = admin_id
            row.reviewed_at = now
            row.reason = None
            row.work_id = work.id
            session.add(
                Message(
                    user_id=row.owner_id,
                    kind="work_review",
                    body=(
                        f"你的投稿「{row.title}」已通过审批"
                        f"（{_review_notice(reviewer, now)}），作品已上架到作品墙。"
                    ),
                    submission_id=row.id,
                    work_id=work.id,
                    created_at=now,
                )
            )
            # 快照在提交前取：提交会让 ORM 过期，之后重新读库既多余，也可能与并发注销撞出 404。
            result = self._to_review(session, row)
            work_id = work.id
            try:
                session.commit()
            except Exception:
                session.rollback()
                # 事务没成：把已经 move 过去的公开副本挪回待审目录，避免留下无主文件。
                try:
                    self._store.restore_work_image(work_id, submission_id)
                except OSError as exc:
                    logger.warning(
                        "work image restore failed work=%d submission=%d error=%s",
                        work_id,
                        submission_id,
                        type(exc).__name__,
                    )
                raise

            logger.info(
                "submission approved submission=%d work=%d admin=%d",
                submission_id,
                work_id,
                admin_id,
            )
            return result

    def reject(self, submission_id: int, admin_id: int, *, reason: str) -> ReviewSubmission:
        """拒绝：理由必填（≤200，去首尾空白）+ 审计 + 消息；不产生作品。"""

        problem = review_reason_problem(reason)
        if problem is not None:
            raise ApiError(ErrorCode.E_BAD_REQUEST, problem)
        clean_reason = reason.strip()
        now = self._clock.now()

        with self._db.session_factory() as session:
            row = self._pending_for_review(session, submission_id, admin_id)
            reviewer = _reviewer_nickname(session, admin_id)
            row.status = "rejected"
            row.reviewed_by = admin_id
            row.reviewed_at = now
            row.reason = clean_reason
            session.add(
                Message(
                    user_id=row.owner_id,
                    kind="work_review",
                    body=(
                        f"你的投稿「{row.title}」未通过审批"
                        f"（{_review_notice(reviewer, now, reason=clean_reason)}）"
                    ),
                    submission_id=row.id,
                    work_id=None,
                    created_at=now,
                )
            )
            result = self._to_review(session, row)
            session.commit()
            logger.info(
                "submission rejected submission=%d admin=%d", submission_id, admin_id
            )

        # 先提交再删副本：提交失败时副本还在，投稿仍是 pending（与撤回同一顺序）。
        try:
            self._store.remove_review_copy(submission_id)
        except OSError as exc:
            logger.warning(
                "review copy remove failed submission=%d error=%s",
                submission_id,
                type(exc).__name__,
            )
        return result

    # ---- 内部 -------------------------------------------------------------
    def _pending_for_review(
        self, session: Session, submission_id: int, admin_id: int
    ) -> Submission:
        """取待审投稿并守住两条红线：不能审自己的、只有 pending 能审。"""

        row = session.get(Submission, submission_id, with_for_update=True)
        if row is None:
            raise SubmissionNotFound(str(submission_id))
        if row.owner_id == admin_id:
            raise ApiError(ErrorCode.E_FORBIDDEN, "不能审批自己的投稿")
        if row.status != "pending":
            raise SubmissionInvalid("只有待审的投稿可以审批")
        return row

    @staticmethod
    def _to_review(session: Session, row: Submission) -> ReviewSubmission:
        author = session.get(AppUser, row.owner_id)
        # 作者在待审期间一定存在（submission.owner_id 是 ON DELETE CASCADE）；
        # 这里不给不存在的情况编昵称，直接按"没有这条投稿"处理更诚实。
        if author is None:
            raise SubmissionNotFound(str(row.id))
        return ReviewSubmission(
            id=row.id,
            author_nickname=author.nickname,
            status=row.status,
            title=row.title,
            description=row.description,
            hide_prompt=row.hide_prompt,
            attempt_no=row.attempt_no,
            text_degraded=row.text_degraded,
            review_image_available=row.status == "pending" and bool(row.review_image_path),
            created_at=row.created_at,
            reviewed_at=row.reviewed_at,
            reason=row.reason,
            work_id=row.work_id,
            model=row.model,
            model_name=row.model_name,
            positive_prompt=row.positive_prompt,
            negative_prompt=row.negative_prompt,
            steps=row.steps,
            cfg=row.cfg,
            sampler=row.sampler,
            scheduler=row.scheduler,
            denoise=row.denoise,
            seed=row.seed,
            width=row.width,
            height=row.height,
            source_created_at=row.source_created_at,
        )

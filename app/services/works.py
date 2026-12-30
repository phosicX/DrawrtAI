"""作品墙的公开读取与下架（#74 / #75）：已通过审批的作品，游客可见。

作品是**快照**，不是对源图的引用（ADR-0007 §6/§7）：这里只读 `work` 表与 `var/works/<id>.webp`，
从不回头碰 `image` 表或源图文件。因此源图被删、过期、作者注销之后，作品仍然可取。

公开面只有三个读取入口：列表、详情、作品自己的图片副本。**没有下载端点**（ADR-0007 §6）。

下架（#75，ADR-0007 §4）是 `approved → offline` 的唯一动作：作者可自行下架、管理员可强制
下架（理由必填）。两者都在这里落地，因为「作品是否还在墙上」的判断只该有一处：

- **立即生效**：`offline_at` 一写，列表 / 详情 / 取图三处同时看不到它；对非属主与非管理员
  一律 404（不做「已下架」与「不存在」的区分）。属主与管理员仍能读到详情与副本——那是
  「追溯自己下架了什么」，不是公开面。
- **通知作者**：写一条 `work_review` 消息（与通过 / 拒绝同一种 kind，ADR-0007 §8）；
  作者注销后没有收信人，就不写。
- **留痕与作品同寿命**：「谁下架的」另存一份昵称快照在作品行（#90，与 #86 的审批人快照
  对称）——消息只是通知，作者注销就随账号级联删除，作品行才是审计答案。
- **投稿行跟着翻状态**：`approved → offline`（ADR-0007 §4 的状态机），这一翻同时释放
  「同一资产只能有一条 approved」与已通过配额，作者可以重新投稿（ADR-0007 §3）。
  作品行本身留着（含公开副本）——它是快照，恢复上架是以后的事，不由这张票发明。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.clock import Clock
from app.core.errors import ApiError, ErrorCode
from app.db.engine import Database
from app.db.models import AppUser, Message, Submission, Work
from app.services.accounts import Account
from app.services.images import ImageGone, ImageStore

logger = logging.getLogger("drawrtai")

#: 作品墙每页条数（ADR-0007 §6：通过时间倒序、每页 20）。
PAGE_SIZE = 20

#: 强制下架理由上限：与 `work.offline_reason` / `submission.reason` 的 `String(200)` 同值。
OFFLINE_REASON_MAX_CHARS = 200


class WorkNotFound(Exception):
    """没有这件作品，或者它已经下架：公开面统一 404（不泄露存在性）。"""


@dataclass(frozen=True, slots=True)
class WorkSummary:
    """作品墙上的一条：只放墙要显示的字段，提示词留给详情。"""

    id: int
    title: str
    author_nickname: str
    width: int
    height: int
    approved_at: datetime


@dataclass(frozen=True, slots=True)
class WorkDetail:
    """作品详情的全部公开字段（ADR-0007 §6：作者、标题、描述、元数据；不含下载地址）。

    `hide_prompt=1` 的作品，正负提示词在库里就是 NULL（ADR-0007 §3），这里如实是 None；
    `is_owner` 是「当前请求者是不是作者」——只用来决定页面给不给下架按钮，不是鉴权。
    """

    id: int
    title: str
    description: str | None
    author_nickname: str
    hide_prompt: bool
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
    approved_at: datetime
    offline_at: datetime | None
    offline_reason: str | None
    offline_by_nickname: str | None
    is_owner: bool


@dataclass(frozen=True, slots=True)
class WorkPage:
    works: list[WorkSummary]
    total: int
    page: int
    page_size: int


def _author_label(work: Work) -> str:
    """作者注销后 `owner_id` 被置空：墙上一律显示「已注销」，不回显旧昵称。"""

    return work.author_nickname if work.owner_id is not None else "已注销"


def _can_look_behind_the_wall(work: Work, viewer: Account | None) -> bool:
    """下架后的作品只对「属主与管理员」继续可见（追溯自己的下架 / 处理申诉）。

    游客与他人一律 404：不泄露「这件作品存在过」。
    """

    if viewer is None:
        return False
    if viewer.role == "admin":
        return True
    return work.owner_id is not None and work.owner_id == viewer.id


def offline_reason_problem(reason: str) -> str | None:
    """强制下架理由：去首尾空白后必须非空，且不超过库列上限（ADR-0007 §5）。"""

    stripped = reason.strip()
    if not stripped:
        return "强制下架必须填写理由"
    if len(stripped) > OFFLINE_REASON_MAX_CHARS:
        return f"下架理由不能超过 {OFFLINE_REASON_MAX_CHARS} 个字符"
    return None


class Works:
    """`work` 表的公开读取与下架。每个方法一个短事务，不跨请求持有。"""

    def __init__(self, db: Database, store: ImageStore, clock: Clock) -> None:
        self._db = db
        self._store = store
        self._clock = clock

    def list_public(self, *, page: int = 1) -> WorkPage:
        """通过时间倒序分页；下架的作品不计入也不返回。"""

        with self._db.session_factory() as session:
            visible = Work.offline_at.is_(None)
            total = int(
                session.scalar(
                    select(func.count()).select_from(Work).where(visible)
                )
                or 0
            )
            rows = list(
                session.scalars(
                    select(Work)
                    .where(visible)
                    .order_by(Work.approved_at.desc(), Work.id.desc())
                    .offset((page - 1) * PAGE_SIZE)
                    .limit(PAGE_SIZE)
                ).all()
            )
            return WorkPage(
                works=[
                    WorkSummary(
                        id=row.id,
                        title=row.title,
                        author_nickname=_author_label(row),
                        width=row.width,
                        height=row.height,
                        approved_at=row.approved_at,
                    )
                    for row in rows
                ],
                total=total,
                page=page,
                page_size=PAGE_SIZE,
            )

    def get_public(self, work_id: int, *, viewer: Account | None = None) -> WorkDetail:
        """单件作品的详情；不存在 / 已下架对非属主与非管理员统一 404。

        `viewer` 同时决定两件事：`is_owner`（页面给不给「下架作品」按钮），以及下架后的
        可见性——属主与管理员仍能读到详情（含 `offline_at` / `offline_reason`），用来追溯；
        其余人（含未登录）看到的是与「不存在」同一种 404。
        隐藏提示词的作品，作者本人这里也一样拿不到提示词。
        """

        with self._db.session_factory() as session:
            row = session.get(Work, work_id)
            if row is None:
                raise WorkNotFound(str(work_id))
            if row.offline_at is not None and not _can_look_behind_the_wall(row, viewer):
                raise WorkNotFound(str(work_id))
            return _to_detail(row, viewer_id=viewer.id if viewer is not None else None)

    def read_image(self, work_id: int, *, viewer: Account | None = None) -> bytes:
        """作品自己的公开副本；不存在 / 已下架（非属主与非管理员）都按 404。"""

        with self._db.session_factory() as session:
            row = session.get(Work, work_id)
            if row is None:
                raise WorkNotFound(str(work_id))
            if row.offline_at is not None and not _can_look_behind_the_wall(row, viewer):
                raise WorkNotFound(str(work_id))
        try:
            return self._store.read_work_image(work_id)
        except ImageGone as exc:
            raise WorkNotFound(str(work_id)) from exc

    def take_offline(
        self,
        work_id: int,
        *,
        account_id: int,
        as_admin: bool,
        reason: str | None = None,
    ) -> WorkDetail:
        """下架一件作品（作者本人 / 管理员强制），立即生效并通知作者（ADR-0007 §4 / §5）。

        - 作者：只能下架自己的作品；别人的与不存在的都回 404（防枚举，ADR-0006 §4）。
        - 管理员：任何可见作品都能强制下架，理由去首尾空白后必填、≤200；
          管理员没有「恢复上架」入口——这张票只做「下架」。
        - 已下架的作品再下架一次按 404 处理：它已经不在公开面上，动作也该没有对象。
        - 「谁下架的」另存一份快照到作品行（`offline_by_nickname`，#90）：昵称取**动作那一刻**
          的账号昵称（管理员与作者都可能改过名），通知随作者注销一起没而作品行还在，答案必须
          写在作品自己身上（与 #86 的审批人快照同一口径）。
        """

        clean_reason: str | None = None
        if as_admin:
            problem = offline_reason_problem(reason or "")
            if problem is not None:
                raise ApiError(ErrorCode.E_BAD_REQUEST, problem)
            clean_reason = (reason or "").strip()

        now = self._clock.now()
        with self._db.session_factory() as session:
            row = session.get(Work, work_id, with_for_update=True)
            if row is None or row.offline_at is not None:
                raise WorkNotFound(str(work_id))
            if not as_admin and row.owner_id != account_id:
                # 别人的作品与不存在同一种回答：下架按钮只在自己页面上出现，这里不泄露。
                raise WorkNotFound(str(work_id))

            # 下架人昵称一律取**当下**的账号昵称：管理员强制下架与作者自下架都可能发生在
            # 改过昵称之后，用 `author_nickname`（通过审批时的快照）会答错人（#90）。
            offline_by = _offline_actor_nickname(session, account_id)
            row.offline_at = now
            row.offline_reason = clean_reason
            # 「谁下架的」写进作品行（#90）：消息会随作者注销级联删除，作品比消息活得久。
            row.offline_by_nickname = offline_by
            self._follow_submission(session, row)
            self._notify_author(session, row, offline_by=offline_by, now=now, reason=clean_reason)
            detail = _to_detail(row, viewer_id=account_id)
            owner_id = row.owner_id
            session.commit()

        logger.info(
            "work offline work=%d offline_by=%d admin=%s owner=%s",
            work_id,
            account_id,
            as_admin,
            owner_id,
        )
        return detail

    def sweep_orphans(self) -> int:
        """启动清点：把 `data_dir/works/` 里不在库的副本移进隔离目录
        （撤回 / 被拒 / 崩溃残留；#121）。"""

        with self._db.session_factory() as session:
            # 下架的作品也保留副本（作品行还在），所以清点按"作品行存在"而不是"可见"。
            work_ids = set(session.scalars(select(Work.id)))
            pending_submissions = set(
                session.scalars(
                    select(Submission.id).where(Submission.status == "pending")
                )
            )
        return self._store.quarantine_orphan_works(pending_submissions, work_ids)

    # ---- 内部 -------------------------------------------------------------
    @staticmethod
    def _follow_submission(session: Session, work: Work) -> None:
        """投稿行跟着翻 `approved → offline`：释放「同一资产只能有一条 approved」与配额。

        作品行不一定还有投稿（注销时 `submission_id` 被置空），所以按存在性处理；
        也没必要重新检查 `approved`：作品只有在通过时才会生成，对应投稿必然是 approved。
        不碰 `submission.reason`：那是审批拒绝理由，下架理由记在作品行与通知里。
        """

        if work.submission_id is None:
            return
        submission = session.get(Submission, work.submission_id)
        if submission is None:
            return
        submission.status = "offline"

    def _notify_author(
        self,
        session: Session,
        work: Work,
        *,
        offline_by: str,
        now: datetime,
        reason: str | None,
    ) -> None:
        """给作者写一条 `work_review` 消息；作者已注销（`owner_id` 为空）时没有收信人。"""

        if work.owner_id is None:
            return
        moment = now.strftime("%Y-%m-%d %H:%M")
        if reason is None:
            body = f"你的作品「{work.title}」已下架（{moment} UTC），不再出现在作品墙。"
        else:
            body = (
                f"你的作品「{work.title}」已被管理员下架"
                f"（管理员：{offline_by}，{moment} UTC：{reason}），不再出现在作品墙。"
            )
        session.add(
            Message(
                user_id=work.owner_id,
                kind="work_review",
                body=body,
                submission_id=work.submission_id,
                work_id=work.id,
                created_at=now,
            )
        )


def _offline_actor_nickname(session: Session, account_id: int) -> str:
    """下架人昵称快照（#90）：动作之后账号注销，作品行仍要能回答「谁下架的」。

    取的是**动作那一刻**的昵称，不是通过审批时的快照——作者可以改昵称，答错人等于没留痕。
    账号由鉴权保证存在；万一取不到就拒绝动作，绝不往作品行 / 通知里写一个编出来的名字
    （与 `app.services.publication._reviewer_nickname` 同一口径）。
    """

    account = session.get(AppUser, account_id)
    if account is None:
        raise ApiError(ErrorCode.E_FORBIDDEN, "下架人账号已不存在")
    return account.nickname


def _to_detail(work: Work, *, viewer_id: int | None) -> WorkDetail:
    # hide_prompt 是展示开关：写入侧就不该把提示词落库，读取侧再兜一层，
    # 历史数据 / 手改数据库也不会漏（作者自己也看不到，参数不是私有数据）。
    prompts_visible = not work.hide_prompt
    return WorkDetail(
        id=work.id,
        title=work.title,
        description=work.description,
        author_nickname=_author_label(work),
        hide_prompt=work.hide_prompt,
        model=work.model,
        model_name=work.model_name,
        positive_prompt=work.positive_prompt if prompts_visible else None,
        negative_prompt=work.negative_prompt if prompts_visible else None,
        steps=work.steps,
        cfg=work.cfg,
        sampler=work.sampler,
        scheduler=work.scheduler,
        denoise=work.denoise,
        seed=work.seed,
        width=work.width,
        height=work.height,
        source_created_at=work.source_created_at,
        approved_at=work.approved_at,
        offline_at=work.offline_at,
        offline_reason=work.offline_reason,
        offline_by_nickname=work.offline_by_nickname,
        is_owner=work.owner_id is not None and work.owner_id == viewer_id,
    )

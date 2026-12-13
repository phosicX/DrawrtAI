"""投稿（#73）：把资产里的一张图投给画廊审核（ADR-0007 §1–§5）。

本票只做「进待审」这一半：创建 / 列表 / 撤回，以及审阅副本的落盘。通过 / 拒绝 / 下架
由 #74 的审批流负责；这里写下的 `status=pending`、`review_image_path`、`text_degraded`
就是交给它的全部输入。

五条不变量：

1. **只投资产里的图**：归属、过期、审核命中都复用 `ImageLibrary` 的判据——
   别人的图和不存在同回 404（ADR-0006 §4），已过期回 410。
2. **上限来自 ADR-0007 §2**：每用户 pending ≤ `SUBMIT_PENDING_MAX`（默认 5）、
   approved ≤ `SUBMIT_APPROVED_MAX`（默认 20）；同一资产同时只能有一条 pending / approved。
   另外同一资产**累计投稿次数**（撤回、被拒都算，#84）≤ `SUBMIT_ATTEMPT_MAX`（默认 10）。
3. **被拒可重投，但必须改**：同一资产累计被拒 3 次后锁定；被拒后再次投稿时标题或描述
   至少有一项与最近一次被拒的不同（withdrawn / offline 不算被拒，也不解除锁定）。
4. **审阅副本是展示图字节直拷**：`var/works/pending/<id>.webp`，不缩放、不重编码
   （ADR-0007 §5）；拒绝 / 撤回 / 创建失败都删副本，不留下无主文件。
5. **已终结历史有界**（#84）：每用户只留最近 `SUBMIT_HISTORY_MAX`（默认 20）条 withdrawn，
   超出的行物理删除、残留副本一并删掉；每个资产的**最新一行**永不删——`attempt_no` 靠它兜底计数。
   `rejected` 不进清理：它是「被拒 3 次锁定」与「被拒后必须改文案」的记忆，删了就把两条规则清零。

并发取舍与资产配额一致：计数与插入在同一个进程锁里，单机低并发下不会超限；
多进程部署不在 v0.3 范围内。
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from typing import Literal, cast

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.core.clock import Clock
from app.core.errors import ApiError, ErrorCode
from app.core.logging import prompt_fingerprint
from app.db.engine import Database
from app.db.models import Asset as AssetRow
from app.db.models import Image as ImageRow
from app.db.models import Submission as SubmissionRow
from app.services.images import ImageGone, ImageLibrary, ImageNotFound, ImageStore
from app.services.text_gate import TextGate, describe_categories

logger = logging.getLogger("drawrtai")

#: 同一资产累计被拒多少次后锁定（ADR-0007 §4）。
REJECTION_LIMIT = 3

#: 投稿状态，与 `ck_submission_status` / `app.models.api.SubmissionStatus` 同值（ADR-0007 §4）。
SubmissionStatus = Literal["pending", "approved", "rejected", "withdrawn", "offline"]
LimitReason = Literal["pending", "approved", "duplicate", "locked", "attempts"]

#: 会被历史清理删掉的状态：只有 `withdrawn`。
#:
#: `rejected` 不能删——「被拒 3 次锁定」与「被拒后必须改文案」都是**按这些行**记忆的，
#: 删掉等于把两条规则清零（#84 自审抓到的洞）；好在每资产最多 3 条 rejected 就被锁住，
#: 它本身有界，不需要靠清理收敛。`pending` / `approved` 走各自配额，`offline` 不在此列。
PRUNED_STATUSES: tuple[str, ...] = ("withdrawn",)


class SubmissionNotFound(Exception):
    """没有这条投稿，或者不是你的：404（与"不存在"同形，ADR-0006 §4）。"""


class SubmissionAssetNotFound(Exception):
    """资产里没有这张图 / 不是你的：404（复用图片端点的防枚举口径）。"""


class SubmissionAssetGone(Exception):
    """资产里的图已过保留期（正常不会发生：资产豁免保留期，但取图竞态仍按 410 收口）。"""


class SubmissionInvalid(Exception):
    """标题、描述或状态迁移不合法：400 `E_BAD_REQUEST`。"""


class SubmissionLimit(Exception):
    """pending / approved 达上限、该资产已被拒满 3 次或累计投稿次数到顶：409 `E_SUBMIT_LIMIT`。"""

    def __init__(self, reason: LimitReason, *, maximum: int) -> None:
        super().__init__(reason)
        self.reason: LimitReason = reason
        self.maximum = maximum


@dataclass(frozen=True, slots=True)
class SubmissionItem:
    """一条投稿的对外形状；提示词快照不在这里（审批页 #74 自己按 id 取）。"""

    id: int
    asset_id: int
    image_id: int
    title: str
    description: str | None
    hide_prompt: bool
    status: SubmissionStatus
    attempt_no: int
    text_degraded: bool
    work_id: int | None
    created_at: datetime
    reviewed_at: datetime | None
    reason: str | None


class SubmissionService:
    """`submission` 表：创建（进待审）/ 我的列表 / 撤回。每个方法一个短事务。"""

    def __init__(
        self,
        db: Database,
        clock: Clock,
        images: ImageLibrary,
        store: ImageStore,
        text_gate: TextGate,
        *,
        max_pending: int,
        max_approved: int,
        max_attempts: int,
        history_max: int,
    ) -> None:
        self._db = db
        self._clock = clock
        self._images = images
        self._store = store
        self._text_gate = text_gate
        self._max_pending = max_pending
        self._max_approved = max_approved
        self._max_attempts = max_attempts
        self._history_max = history_max
        # 计数与插入之间必须没有窗口：单机低并发下这样就不会两个请求同时从 N-1 通过。
        self._lock = threading.Lock()

    # ---- 路由用 -----------------------------------------------------------
    def create(
        self,
        owner_id: int,
        *,
        role: str,
        asset_id: int,
        title: str,
        description: str | None,
        hide_prompt: bool,
    ) -> SubmissionItem:
        if role == "admin":
            # ADR-0007 §2：管理员审批作品，不能同时是作者——规则放在服务层，非 HTTP 调用也绕不过。
            raise ApiError(ErrorCode.E_FORBIDDEN, "管理员不能投稿")

        clean_title, clean_description = self._clean_text(title, description)

        # 先过一次只读归属：便宜且能把 404 挡在审核之前（不审别人的图）。
        self._require_live_asset(owner_id, asset_id)

        # L1 在计数与落行之前：命中即拒，不占名额、不耗拒绝次数（ADR-0007 §3）。
        degraded = self._screen_text(clean_title, clean_description)

        with self._lock, self._db.session_factory() as session:
            # 锁外读的快照可能已经过期（资产被移出 / 图被删）；锁内重新确认一次。
            asset = self._live_asset(session, owner_id, asset_id)
            image = session.get(ImageRow, asset.image_id)
            if image is None or image.owner_id != owner_id:
                raise SubmissionAssetNotFound(str(asset_id))

            self._require_room(session, owner_id, asset_id)
            self._require_resubmit_change(
                session, owner_id, asset_id, clean_title, clean_description
            )

            # 在 flush 之前取字节：读盘 / 转码时不要占着 SQLite 的写事务。
            try:
                data = self._images.read_display(image.id, owner_id)
            except ImageNotFound as exc:
                raise SubmissionAssetNotFound(str(asset_id)) from exc
            except ImageGone as exc:
                raise SubmissionAssetGone(str(asset_id)) from exc

            row = SubmissionRow(
                owner_id=owner_id,
                asset_id=asset_id,
                image_id=image.id,
                title=clean_title,
                description=clean_description,
                hide_prompt=hide_prompt,
                status="pending",
                attempt_no=self._last_attempt_no(session, owner_id, asset_id) + 1,
                model=image.model,
                model_name=image.model_name,
                positive_prompt=None if hide_prompt else image.positive_prompt,
                negative_prompt=None if hide_prompt else image.negative_prompt,
                steps=image.steps,
                cfg=image.cfg,
                sampler=image.sampler,
                scheduler=image.scheduler,
                denoise=image.denoise,
                seed=image.seed,
                width=image.width,
                height=image.height,
                source_created_at=image.created_at,
                created_at=self._clock.now(),
                text_degraded=degraded,
            )
            session.add(row)
            try:
                session.flush()
                path = self._store.write_review_copy(row.id, data)
                row.review_image_path = str(path)
                pruned = self._prune_history(session, owner_id)
                session.commit()
            except Exception:
                session.rollback()
                if row.id is not None:
                    self._store.remove_review_copy(row.id)
                raise

            self._discard_copies(pruned)
            logger.info(
                "submission created user=%d submission=%d asset=%d degraded=%s",
                owner_id,
                row.id,
                asset_id,
                degraded,
            )
            return _to_item(row)

    def list_for_owner(self, owner_id: int) -> list[SubmissionItem]:
        """我的投稿，最新在前；不分页——条数由配额与历史清理兜住上界（#84）。

        上界 = pending ≤5 + approved ≤20 + 每个资产最新一行 + 最近 `SUBMIT_HISTORY_MAX` 条历史，
        还要加「每资产 ≤3 条 rejected」（被拒即锁，本身有界）。也就是「资产张数（`ASSET_MAX` 兜底）
        + 历史条数 + 配额」这个量级，不是无界增长。`offline` 不在清理范围里：它只能由
        「审批通过 → 下架」产生，作者每攒一条都要先过一次人工审批。
        """

        with self._db.session_factory() as session:
            rows = session.scalars(
                select(SubmissionRow)
                .where(SubmissionRow.owner_id == owner_id)
                .order_by(SubmissionRow.created_at.desc(), SubmissionRow.id.desc())
            ).all()
            return [_to_item(row) for row in rows]

    def withdraw(self, submission_id: int, owner_id: int) -> SubmissionItem:
        """撤回待审投稿。已撤回的再撤一次是幂等成功；其它状态一律 400。"""

        with self._lock, self._db.session_factory() as session:
            row = session.scalar(
                select(SubmissionRow).where(
                    SubmissionRow.id == submission_id,
                    SubmissionRow.owner_id == owner_id,
                )
            )
            if row is None:
                raise SubmissionNotFound(str(submission_id))
            if row.status == "withdrawn":
                return _to_item(row)
            if row.status != "pending":
                raise SubmissionInvalid("只有待审的投稿可以撤回")

            row.status = "withdrawn"
            pruned = self._prune_history(session, owner_id)
            session.commit()
            logger.info(
                "submission withdrawn user=%d submission=%d", owner_id, submission_id
            )
            item = _to_item(row)

        # 先提交再删副本：反过来的话，提交失败会留下一条 pending 却没有审阅图。
        # 删不掉只留一个无主文件，不影响状态；#74 的清理与启动清点会兜底。
        self._discard_copies([submission_id, *pruned])
        return item

    # ---- 内部 -------------------------------------------------------------
    def _clean_text(self, title: str, description: str | None) -> tuple[str, str | None]:
        clean_title = title.strip()
        if not clean_title:
            raise SubmissionInvalid("标题不能为空")
        if len(clean_title) > 40:
            raise SubmissionInvalid("标题不能超过 40 个字符")
        clean_description = (description or "").strip() or None
        if clean_description is not None and len(clean_description) > 300:
            raise SubmissionInvalid("描述不能超过 300 个字符")
        return clean_title, clean_description

    def _require_live_asset(self, owner_id: int, asset_id: int) -> AssetRow:
        """锁外的便宜预检：归属 / 在资产里；锁内还会再查一次。"""
        with self._db.session_factory() as session:
            return self._live_asset(session, owner_id, asset_id)

    def _live_asset(self, session: Session, owner_id: int, asset_id: int) -> AssetRow:
        """资产必须是**活跃**的（`removed_at IS NULL`）；移出的资产不能再投稿。"""

        asset = session.scalar(
            select(AssetRow).where(
                AssetRow.id == asset_id,
                AssetRow.owner_id == owner_id,
                AssetRow.removed_at.is_(None),
            )
        )
        if asset is None:
            raise SubmissionAssetNotFound(str(asset_id))
        return asset

    def _require_room(self, session: Session, owner_id: int, asset_id: int) -> None:
        # 三条「按资产」的锁比按用户的配额更具体，先判：已经在审 / 已上架、被拒满 3 次、
        # 累计投稿次数到顶，都比"你还剩多少名额"更能解释发生了什么（#84 加了第三条）。
        if self._count_rows(
            session, owner_id, ("pending", "approved"), asset_id=asset_id
        ):
            raise SubmissionLimit("duplicate", maximum=1)

        if (
            self._count_rows(session, owner_id, ("rejected",), asset_id=asset_id)
            >= REJECTION_LIMIT
        ):
            raise SubmissionLimit("locked", maximum=REJECTION_LIMIT)

        # 撤回也算一次：否则「投稿 → 撤回」是个不花次数的循环，每次都过一次 L1（#84）。
        if self._last_attempt_no(session, owner_id, asset_id) >= self._max_attempts:
            raise SubmissionLimit("attempts", maximum=self._max_attempts)

        if self._count_rows(session, owner_id, ("pending",)) >= self._max_pending:
            raise SubmissionLimit("pending", maximum=self._max_pending)

        if self._count_rows(session, owner_id, ("approved",)) >= self._max_approved:
            raise SubmissionLimit("approved", maximum=self._max_approved)

    def _count_rows(
        self,
        session: Session,
        owner_id: int,
        statuses: tuple[str, ...],
        *,
        asset_id: int | None = None,
    ) -> int:
        """按状态数行；给了 `asset_id` 就只数那张资产的。"""

        statement = (
            select(func.count())
            .select_from(SubmissionRow)
            .where(
                SubmissionRow.owner_id == owner_id,
                SubmissionRow.status.in_(statuses),
            )
        )
        if asset_id is not None:
            statement = statement.where(SubmissionRow.asset_id == asset_id)
        return session.scalar(statement) or 0

    def _last_attempt_no(self, session: Session, owner_id: int, asset_id: int) -> int:
        """该资产已经投过几次（0 = 还没投过）；被清理的历史不影响它，见 `_prune_history`。"""

        return (
            session.scalar(
                select(func.max(SubmissionRow.attempt_no)).where(
                    SubmissionRow.owner_id == owner_id,
                    SubmissionRow.asset_id == asset_id,
                )
            )
            or 0
        )

    def _prune_history(self, session: Session, owner_id: int) -> list[int]:
        """把已终结历史收敛到最近 `history_max` 条，返回被删掉的行 id（#84）。

        两条口径：

        - 只删 `withdrawn`：`rejected` 是「被拒 3 次锁定」与「被拒后必须改文案」的记忆，
          删了就把两条规则清零；它自己每资产最多 3 条，本来就有界；
        - **每个资产的最新一行永不删**：`attempt_no` 由它兜底计数，删了等于把累计次数清零，
          用户就能拿别的资产把计数刷掉（`docs/adr/0007 §4`）。
        """

        latest_per_asset = (
            select(func.max(SubmissionRow.id))
            .where(SubmissionRow.owner_id == owner_id)
            .group_by(SubmissionRow.asset_id)
        )
        stale = session.scalars(
            select(SubmissionRow.id)
            .where(
                SubmissionRow.owner_id == owner_id,
                SubmissionRow.status.in_(PRUNED_STATUSES),
                SubmissionRow.id.not_in(latest_per_asset),
            )
            .order_by(SubmissionRow.id.desc())
        ).all()
        # `stale` 按 id 倒序，前 `history_max` 条就是最近的那些，剩下的才是要删的。
        doomed = list(stale[self._history_max :])
        if doomed:
            session.execute(delete(SubmissionRow).where(SubmissionRow.id.in_(doomed)))
            logger.info(
                "submission history pruned user=%d removed=%d kept=%d",
                owner_id,
                len(doomed),
                len(stale) - len(doomed),
            )
        return doomed

    def _discard_copies(self, submission_ids: Iterable[int]) -> None:
        """删审阅副本；删不掉只留一个无主文件，不影响已经提交的状态（#74 的启动清点兜底）。"""

        for submission_id in submission_ids:
            try:
                self._store.remove_review_copy(submission_id)
            except OSError as exc:
                logger.warning(
                    "submission review copy remove failed submission=%d error=%s",
                    submission_id,
                    type(exc).__name__,
                )

    def _require_resubmit_change(
        self,
        session: Session,
        owner_id: int,
        asset_id: int,
        title: str,
        description: str | None,
    ) -> None:
        """被拒后重投：标题或描述至少改一项，否则 400（ADR-0007 §4）。"""

        last_rejected = session.scalar(
            select(SubmissionRow)
            .where(
                SubmissionRow.owner_id == owner_id,
                SubmissionRow.asset_id == asset_id,
                SubmissionRow.status == "rejected",
            )
            .order_by(SubmissionRow.id.desc())
            .limit(1)
        )
        if last_rejected is None:
            return
        if title == last_rejected.title and description == last_rejected.description:
            raise SubmissionInvalid("上次被拒后请先修改标题或描述再投稿")

    def _screen_text(self, title: str, description: str | None) -> bool:
        """标题 + 描述过 L1；返回是否降级（云端复核不可用）。

        命中时抛 `ApiError(E_BLOCKED_TEXT)`，任务不建、行不落、次数不耗。日志只记规则 id、
        类别与指纹，永不记原文（AGENTS.md §5）。
        """

        text = f"{title}\n{description}" if description else title
        decision = self._text_gate.review(text)
        if decision.blocked:
            logger.warning(
                "submission l1 blocked rules=%s categories=%s text_fp=%s",
                ",".join(decision.rules) or "-",
                ",".join(category.value for category in decision.categories) or "-",
                prompt_fingerprint(text),
            )
            raise ApiError(
                ErrorCode.E_BLOCKED_TEXT,
                f"标题或描述未通过文本审核（{describe_categories(decision.categories)}）",
                detail={
                    "categories": [category.value for category in decision.categories],
                    "rules": list(decision.rules),
                },
            )
        return decision.degraded


def _to_item(row: SubmissionRow) -> SubmissionItem:
    return SubmissionItem(
        id=row.id,
        asset_id=row.asset_id,
        image_id=row.image_id,
        title=row.title,
        description=row.description,
        hide_prompt=row.hide_prompt,
        status=cast(SubmissionStatus, row.status),
        attempt_no=row.attempt_no,
        text_degraded=row.text_degraded,
        work_id=row.work_id,
        created_at=row.created_at,
        reviewed_at=row.reviewed_at,
        reason=row.reason,
    )

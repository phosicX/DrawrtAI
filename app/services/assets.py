"""资产（#71）：用户把自产图标记成「可再次使用」（v0.3 的消费场景是投稿）。

四条不变量：

1. **永久保留**：在资产里的图不受保留期约束（ADR-0006 §5）；移出只摘标记、不删图，
   移出后立刻按原来的 `created_at` 重新受保留期约束（可能当场就过期）。
2. **幂等**：同一张图重复加入不新增行、不刷新 `added_at`；已移出的再移出也是 204。
3. **配额**：每用户活跃资产（`removed_at IS NULL`）上限 `ASSET_MAX`（默认 200），
   超出回 `AssetFull`；已在资产里的图重复加入不占新名额，所以满额也不会失败。
4. **归属**：加入前先过图片那套判据（`ImageLibrary.card`）——没有这张行、不是自己的、
   或命中审核（从未落库）都是 `ImageNotFound`；加入前就已经过期的图 `ImageGone`（410），
   不能让一张像素已被清理的图"永久保留"成点不开的卡片。

资产的判据只认 `removed_at IS NULL`：移出的行保留 `removed_at`，所以同一个 DELETE 重复发仍然成功、
重新加入能刷新"本次加入"的时间。图片行被硬删时 `asset` 行随外键级联删除——标记不能指向一张
不存在的图，因此"移出过"的历史只覆盖图片还活着的窗口（#73 的投稿次数记在 `submission.attempt_no`）。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.clock import Clock
from app.db.engine import Database
from app.db.models import Asset as AssetRow
from app.db.models import Image as ImageRow
from app.services.images import ImageLibrary, ImageSummary, summary_of

logger = logging.getLogger("drawrtai")


class AssetNotFound(Exception):
    """没有这条资产标记，或者不是你的：404（与"不存在"同形，ADR-0006 §4）。"""


class AssetFull(Exception):
    """活跃资产已达 `ASSET_MAX`：409 `E_ASSET_FULL`。"""


@dataclass(frozen=True, slots=True)
class AssetItem:
    """资产列表的一项：卡片字段 + **本次**加入资产的时间 + asset 行主键。

    `asset_id` 是 `asset` 表主键，与 `image.id`（图片 id）是两套编号：卡片上的 `id` 仍是图片 id，
    投稿（`submission.asset_id` 的外键）才用 `asset_id`（#96）。
    """

    asset_id: int
    image: ImageSummary
    added_at: datetime


class AssetLibrary:
    """`asset` 表：加入 / 移出 / 列表。线程安全边界与其它服务一致，每个方法一个短事务。"""

    def __init__(
        self,
        db: Database,
        clock: Clock,
        images: ImageLibrary,
        *,
        max_assets: int,
    ) -> None:
        self._db = db
        self._clock = clock
        #: 归属与过期判据复用图片服务：资产不能自己另写一套"这图是不是你的"。
        self._images = images
        self._max_assets = max_assets

    def list_assets(self, owner_id: int) -> list[AssetItem]:
        """当前在资产里的图，最新加入在前（按本次加入的时间，不是图片生成时间）。

        不分页：活跃资产上限是 `ASSET_MAX`（默认 200），一次拉回来比给一个 200 行的表配游标简单。
        """

        with self._db.session_factory() as session:
            rows = session.execute(
                select(AssetRow, ImageRow)
                .join(ImageRow, ImageRow.id == AssetRow.image_id)
                .where(AssetRow.owner_id == owner_id, AssetRow.removed_at.is_(None))
                .order_by(AssetRow.created_at.desc(), AssetRow.id.desc())
            ).all()
        return [
            _item(asset_row, summary_of(image_row, in_asset=True))
            for asset_row, image_row in rows
        ]

    def add(self, image_id: int, owner_id: int) -> AssetItem:
        """加入资产；已在资产里时原样返回（幂等，不刷新 `added_at`）。

        **幂等先于交付性**：这张图已经在资产里时直接返回，不再要求原件还在——重复加入的结论必须
        与第一次一致（原件是事后被清理/手工删掉的，不该让同一个请求第二次变成 410）。

        不在资产里时才用 `ImageLibrary.card` 把"不存在 / 不是你的 / 已过期"三类挡掉：命中审核的图
        没有行，所以这里永远见不到它（不是靠前端藏按钮）。
        """

        existing = self._active_item(image_id, owner_id)
        if existing is not None:
            return existing
        card = self._images.require_card(image_id, owner_id)
        now = self._clock.now()
        with self._db.session_factory() as session:
            row = self._row(session, image_id, owner_id)
            if row is not None and row.removed_at is None:
                # 竞态：两次加入同时到达，另一个请求刚把标记建好。
                return self._item_from_row(session, row)
            self._require_room(session, owner_id)
            if row is None:
                row = AssetRow(owner_id=owner_id, image_id=image_id, created_at=now)
                session.add(row)
            else:
                # 移出后重新加入：`created_at` 记"本次标记"的起点，列表顺序跟着它走。
                row.removed_at = None
                row.created_at = now
            try:
                session.commit()
            except IntegrityError:
                session.rollback()
                existing_row = self._row(session, image_id, owner_id)
                if existing_row is not None and existing_row.removed_at is None:
                    # 并发两次加入：唯一约束 (owner_id, image_id) 兜底，另一个请求已经建好这一行。
                    return self._item_from_row(session, existing_row)
                # 图片在两步之间被并发硬删：外键挡住了这一行，结论是"没有这张图"（404），不是 500。
                raise AssetNotFound(str(image_id)) from None
            logger.info("asset added user=%d image=%d", owner_id, image_id)
            return _item(row, card)

    def _active_item(self, image_id: int, owner_id: int) -> AssetItem | None:
        """已在资产里的一项；没有（或已移出）返回 `None`。"""

        with self._db.session_factory() as session:
            row = self._row(session, image_id, owner_id)
            if row is None or row.removed_at is not None:
                return None
            return self._item_from_row(session, row)

    def _item_from_row(self, session: Session, row: AssetRow) -> AssetItem:
        """标记行 + 对应的图片行 → 列表项；图片行不在（外键本不该允许）按"没有这张图"处理。"""

        image = session.get(ImageRow, row.image_id)
        if image is None or image.owner_id != row.owner_id:
            raise AssetNotFound(str(row.image_id))
        return _item(row, summary_of(image, in_asset=True))

    def remove(self, image_id: int, owner_id: int) -> None:
        """移出资产 = 只摘标记（`removed_at`），不删图、不删收藏、不重置 `created_at`。

        没有这一条标记（从没入过资产 / 不是你的）→ `AssetNotFound`（404）；
        已经移出过的再移出 → 成功且不改时间（同一个请求重复发结论不变）。
        """

        now = self._clock.now()
        with self._db.session_factory() as session:
            row = self._row(session, image_id, owner_id)
            if row is None:
                raise AssetNotFound(str(image_id))
            if row.removed_at is None:
                row.removed_at = now
                session.commit()
                logger.info("asset removed user=%d image=%d", owner_id, image_id)

    def _row(self, session: Session, image_id: int, owner_id: int) -> AssetRow | None:
        """按 (属主, 图片) 取标记行：既可能是活跃的，也可能是移出过的。"""

        return session.scalar(
            select(AssetRow).where(
                AssetRow.owner_id == owner_id, AssetRow.image_id == image_id
            )
        )

    def _require_room(self, session: Session, owner_id: int) -> None:
        """只数**活跃**资产：移出的不占名额，所以"移出一张再加"永远能成（AC）。

        已知取舍（与 `docs/plans/v0.3-plan.md` §2 的投稿唯一性同一类）：`count()` 与
        `insert` 之间没有行锁，单机低并发下两个 PUT 可能同时从 `ASSET_MAX - 1` 通过。
        v0.3 不做计数约束兜底——多出来的那一张是可解释的、可移出的，比给建表脚本加一个
        两种方言写法不同的触发器便宜。
        """

        active = session.scalar(
            select(func.count())
            .select_from(AssetRow)
            .where(AssetRow.owner_id == owner_id, AssetRow.removed_at.is_(None))
        )
        if (active or 0) >= self._max_assets:
            raise AssetFull(str(owner_id))


def _item(asset_row: AssetRow, image: ImageSummary) -> AssetItem:
    """asset 标记行 + 卡片 → 列表项。

    两套编号（`asset_id` 与图片 `id`）只在这里拼一次：加字段不用改列表、加入、重加入三处。
    """

    return AssetItem(asset_id=asset_row.id, image=image, added_at=asset_row.created_at)

"""作品墙的公开读取（#74）：已通过审批的作品，游客可见。

作品是**快照**，不是对源图的引用（ADR-0007 §6/§7）：这里只读 `work` 表与 `var/works/<id>.webp`，
从不回头碰 `image` 表或源图文件。因此源图被删、过期、作者注销之后，作品仍然可取。

公开面只有两个入口（#74 的最简面）：列表与作品自己的图片副本。**没有下载端点**；
详情、复用参数、下架在 #75。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import func, select

from app.db.engine import Database
from app.db.models import Submission, Work
from app.services.images import ImageGone, ImageStore

#: 作品墙每页条数（ADR-0007 §6：通过时间倒序、每页 20）。
PAGE_SIZE = 20


class WorkNotFound(Exception):
    """没有这件作品，或者它已经下架：公开面统一 404（不泄露存在性）。"""


@dataclass(frozen=True, slots=True)
class WorkSummary:
    """作品墙上的一条：只放墙要显示的字段，提示词留给 #75 的详情。"""

    id: int
    title: str
    author_nickname: str
    width: int
    height: int
    approved_at: datetime


@dataclass(frozen=True, slots=True)
class WorkPage:
    works: list[WorkSummary]
    total: int
    page: int
    page_size: int


def _author_label(work: Work) -> str:
    """作者注销后 `owner_id` 被置空：墙上一律显示「已注销」，不回显旧昵称。"""

    return work.author_nickname if work.owner_id is not None else "已注销"


class Works:
    """`work` 表的公开读取。每个方法一个短事务，不跨请求持有。"""

    def __init__(self, db: Database, store: ImageStore) -> None:
        self._db = db
        self._store = store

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

    def read_image(self, work_id: int) -> bytes:
        """作品自己的公开副本；不存在、已下架或副本没了都按 404（公开面口径）。"""

        with self._db.session_factory() as session:
            row = session.get(Work, work_id)
            if row is None or row.offline_at is not None:
                raise WorkNotFound(str(work_id))
        try:
            return self._store.read_work_image(work_id)
        except ImageGone as exc:
            raise WorkNotFound(str(work_id)) from exc

    def sweep_orphans(self) -> int:
        """启动清点：删 `var/works/` 里不在库的副本（撤回 / 被拒 / 崩溃残留）。"""

        with self._db.session_factory() as session:
            # 下架的作品也保留副本（#75 可能恢复），所以清点按"作品行存在"而不是"可见"。
            work_ids = set(session.scalars(select(Work.id)))
            pending_submissions = set(
                session.scalars(
                    select(Submission.id).where(Submission.status == "pending")
                )
            )
        return self._store.remove_orphan_works(pending_submissions, work_ids)

"""用户消息（#53，ADR-0006 §7）：冻结 / 解冻与投稿审批结果会写消息，用户只能读。

职责边界：写入留给管理员操作（`app.services.admin` 在同一个事务里写 `message` 行），
本模块只负责读与"打开消息页即全部标已读"。**不提供删除 / 清空**——消息是可追溯的账号通知，
随注销一起消失（外键级联）。被冻结的用户仍然可以读、可以把未读标掉：冻结只拦"写内容"，
读消息不是写内容，否则用户永远看不到自己被冻结的原因。

v0.3（#69）：每条消息还带 `submission_id` / `work_id`（`work_review` 用它们跳到对应对象）；
`body` 仍是给人读的文本，不承载 id（ADR-0006 §7 / ADR-0007 §8）。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.core.clock import Clock
from app.db.engine import Database
from app.db.models import Message


@dataclass(frozen=True, slots=True)
class MessageItem:
    """一条消息的对外快照。`kind` 受库里的 CHECK 约束。"""

    id: int
    kind: str
    body: str
    submission_id: int | None
    work_id: int | None
    created_at: datetime
    read_at: datetime | None


@dataclass(frozen=True, slots=True)
class MessageList:
    """一次列表读取：消息本身 + 同一口径下的未读数。"""

    messages: list[MessageItem]
    unread: int


def _to_item(row: Message) -> MessageItem:
    return MessageItem(
        id=row.id,
        kind=row.kind,
        body=row.body,
        submission_id=row.submission_id,
        work_id=row.work_id,
        created_at=row.created_at,
        read_at=row.read_at,
    )


class Messages:
    """当前用户的消息读取。每个方法各自开一个短事务会话（与 `Accounts` 同一边界）。"""

    def __init__(self, db: Database, clock: Clock) -> None:
        self._db = db
        self._clock = clock

    def list_for(self, user_id: int) -> MessageList:
        """该用户的全部消息，**最新在前**（同一时刻按 id 倒序兜底）。"""

        with self._db.session_factory() as session:
            rows = list(
                session.scalars(
                    select(Message)
                    .where(Message.user_id == user_id)
                    .order_by(Message.created_at.desc(), Message.id.desc())
                ).all()
            )
            unread = self._count_unread(session, user_id)
        return MessageList(messages=[_to_item(row) for row in rows], unread=unread)

    def unread_count(self, user_id: int) -> int:
        """未读数（导航角标）。与 `list_for` 里的 unread 用同一个查询口径。"""

        with self._db.session_factory() as session:
            return self._count_unread(session, user_id)

    def mark_read(self, user_id: int, message_ids: list[int]) -> int:
        """把**本次看到**的消息标成已读，返回剩余未读数。

        只按 id 标，不按"当前所有未读"标：列表读完之后、标已读之前新到的消息（例如
        管理员刚好解冻）不会被悄悄吞掉，角标仍然显示它。别人的 id 不生效（`user_id`
        一起参与条件），已读的 id 是 no-op。
        """

        now = self._clock.now()
        with self._db.session_factory() as session:
            if message_ids:
                session.execute(
                    update(Message)
                    .where(
                        Message.user_id == user_id,
                        Message.id.in_(message_ids),
                        Message.read_at.is_(None),
                    )
                    .values(read_at=now)
                )
                session.commit()
            return self._count_unread(session, user_id)

    @staticmethod
    def _count_unread(session: Session, user_id: int) -> int:
        return int(
            session.scalar(
                select(func.count())
                .select_from(Message)
                .where(Message.user_id == user_id, Message.read_at.is_(None))
            )
            or 0
        )

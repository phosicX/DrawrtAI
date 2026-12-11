"""管理端服务：用户列表、冻结 / 解冻、建管理员（#51，ADR-0006 §6）。

边界：管理员**只能**看到账号状态，看不到任何用户的图片或提示词；冻结/解冻各写一条
`message` 行（用户消息的唯一来源），并由调用方保证操作者本身是管理员。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError

from app.core.clock import Clock
from app.core.errors import ApiError, ErrorCode
from app.db.engine import Database
from app.db.models import AppUser, Message, UserSession
from app.services.accounts import (
    NICKNAME_MAX_CHARS,
    Account,
    email_problem,
    hash_password,
    nickname_problem,
    normalize_email,
    password_problem,
)

#: 与 `app_user.frozen_reason` 的 `String(200)` 同值：库列是最终裁判，这里提前给出中文提示。
FREEZE_REASON_MAX_CHARS = 200
#: 消息体是 `String(500)`；冻结原因最多 200 字，前缀不会把它撑爆。
MESSAGE_BODY_MAX_CHARS = 500

PAGE_SIZE_DEFAULT = 20
PAGE_SIZE_MAX = 100


@dataclass(frozen=True, slots=True)
class AdminUser:
    """管理列表的一行：只有账号字段，**没有**密码哈希、会话、图片或提示词。"""

    id: int
    email: str
    nickname: str
    role: str
    status: str
    frozen_reason: str | None
    frozen_at: datetime | None
    created_at: datetime
    last_login_at: datetime | None


@dataclass(frozen=True, slots=True)
class UserPage:
    users: list[AdminUser]
    total: int
    page: int
    page_size: int


def freeze_reason_problem(reason: str) -> str | None:
    """冻结原因：去首尾空白后必须非空，且不超过库列上限。"""

    stripped = reason.strip()
    if not stripped:
        return "冻结必须填写原因"
    if len(stripped) > FREEZE_REASON_MAX_CHARS:
        return f"冻结原因不能超过 {FREEZE_REASON_MAX_CHARS} 个字符"
    return None


def _to_admin_user(user: AppUser) -> AdminUser:
    return AdminUser(
        id=user.id,
        email=user.email,
        nickname=user.nickname,
        role=user.role,
        status=user.status,
        frozen_reason=user.frozen_reason,
        frozen_at=user.frozen_at,
        created_at=user.created_at,
        last_login_at=user.last_login_at,
    )


def _to_account(user: AppUser) -> Account:
    return Account(
        id=user.id,
        email=user.email,
        nickname=user.nickname,
        role=user.role,
        status=user.status,
        frozen_reason=user.frozen_reason,
    )


class AdminDirectory:
    """管理端账号操作。每个方法各自开一个短事务会话（与 `Accounts` 同一边界）。"""

    def __init__(self, db: Database, clock: Clock) -> None:
        self._db = db
        self._clock = clock

    def list_users(self, *, page: int = 1, page_size: int = PAGE_SIZE_DEFAULT) -> UserPage:
        """按注册时间倒序分页。页码与页大小由路由层校验（越界回 400，不在这里静默夹取）。"""

        with self._db.session_factory() as session:
            total = int(session.scalar(select(func.count()).select_from(AppUser)) or 0)
            rows = list(
                session.scalars(
                    select(AppUser)
                    .order_by(AppUser.created_at.desc(), AppUser.id.desc())
                    .offset((page - 1) * page_size)
                    .limit(page_size)
                ).all()
            )
        return UserPage(
            users=[_to_admin_user(row) for row in rows],
            total=total,
            page=page,
            page_size=page_size,
        )

    def freeze(self, *, actor_id: int, user_id: int, reason: str) -> AdminUser:
        """冻结：写状态与原因、撤销**全部**会话、给用户写一条消息。"""

        problem = freeze_reason_problem(reason)
        if problem is not None:
            raise ApiError(ErrorCode.E_BAD_REQUEST, problem)
        if actor_id == user_id:
            raise ApiError(ErrorCode.E_BAD_REQUEST, "不能冻结自己")

        clean_reason = reason.strip()
        now = self._clock.now()
        with self._db.session_factory() as session:
            # 行锁把同一个账号的并发冻结/解冻排成队：第二个请求会看到已变更的状态并回 400，
            # 不会写出两条同 kind 的消息（SQLite 忽略 FOR UPDATE，但那里写事务本来就串行）。
            user = session.get(AppUser, user_id, with_for_update=True)
            if user is None:
                raise ApiError(ErrorCode.E_NOT_FOUND)
            if user.status == "frozen":
                raise ApiError(ErrorCode.E_BAD_REQUEST, "该账号已经是冻结状态")

            user.status = "frozen"
            user.frozen_reason = clean_reason
            user.frozen_at = now
            user.updated_at = now
            # 冻结立即生效：不靠 cookie 过期，直接删掉这个人所有的会话行。
            session.execute(delete(UserSession).where(UserSession.user_id == user_id))
            session.add(
                Message(
                    user_id=user_id,
                    kind="frozen",
                    body=f"你的账号已被冻结：{clean_reason}",
                    created_at=now,
                )
            )
            session.commit()
            return _to_admin_user(user)

    def unfreeze(self, *, actor_id: int, user_id: int) -> AdminUser:
        """解冻：清掉冻结原因与时间，再写一条带**原冻结原因**的消息。

        被撤销的会话不会复活，需重新登录。解冻消息重复一遍原因，是为了让这条通知
        自己说得清"为什么被冻过"——冻结消息可能已经被读过很久了（#53 的 AC）。
        """

        if actor_id == user_id:
            raise ApiError(ErrorCode.E_BAD_REQUEST, "不能解冻自己")

        now = self._clock.now()
        with self._db.session_factory() as session:
            user = session.get(AppUser, user_id, with_for_update=True)
            if user is None:
                raise ApiError(ErrorCode.E_NOT_FOUND)
            if user.status != "frozen":
                raise ApiError(ErrorCode.E_BAD_REQUEST, "该账号没有被冻结")

            previous_reason = user.frozen_reason
            user.status = "active"
            user.frozen_reason = None
            user.frozen_at = None
            user.updated_at = now
            body = "你的账号已解冻，可以继续生成。"
            if previous_reason:
                body = f"你的账号已解冻（原冻结原因：{previous_reason}），可以继续生成。"
            session.add(
                Message(
                    user_id=user_id,
                    kind="unfrozen",
                    body=body,
                    created_at=now,
                )
            )
            session.commit()
            return _to_admin_user(user)


def create_admin(
    db: Database,
    clock: Clock,
    *,
    email: str,
    password: str,
    nickname: str | None = None,
    bcrypt_rounds: int = 12,
) -> Account:
    """建一个管理员账号（`scripts/create_admin.py` 的实现；运维工具，不是运行路径）。

    已有邮箱一律拒绝，**不静默提权**：把普通用户改成管理员必须是显式动作。
    """

    normalized = normalize_email(email)
    problem = email_problem(normalized) or password_problem(password)
    if problem is not None:
        raise ApiError(ErrorCode.E_BAD_REQUEST, problem)

    name = (nickname or "").strip() or normalized.split("@", 1)[0][:NICKNAME_MAX_CHARS]
    name_problem = nickname_problem(name)
    if name_problem is not None:
        raise ApiError(ErrorCode.E_BAD_REQUEST, name_problem)

    now = clock.now()
    with db.session_factory() as session:
        taken = session.scalar(select(AppUser.id).where(AppUser.email == normalized))
        if taken is not None:
            raise ApiError(ErrorCode.E_EMAIL_TAKEN)
        user = AppUser(
            email=normalized,
            nickname=name,
            password_hash=hash_password(password, rounds=bcrypt_rounds),
            role="admin",
            created_at=now,
            updated_at=now,
        )
        session.add(user)
        try:
            session.flush()
        except IntegrityError as exc:  # 并发建同名管理员：等唯一索引给答案
            session.rollback()
            raise ApiError(ErrorCode.E_EMAIL_TAKEN) from exc
        session.commit()
    return _to_account(user)
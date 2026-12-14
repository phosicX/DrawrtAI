"""账号与会话（ADR-0006 §2、§3；issue #47）。

职责边界：这里只做"身份"——注册、登录、会话解析与滑动、登出、改昵称、改密码、
过期会话清理。图片归属与历史属于 T3，不在本模块。

三条容易写错的约定（都在 ADR 里钉过）：

- 密码先按**字符数**校验 8–64，再按 **UTF-8 字节数**校验 ≤ 72：bcrypt 按字节截断，
  pyca/bcrypt ≥ 4.1 遇到超长直接 `ValueError`。超限一律 400，**不静默截断**。
- 库里只存 `sha256(token)`；token 本身只出现在浏览器 cookie（HttpOnly、SameSite=Lax）。
- 时间一律取 `Clock.now()`（naive UTC）：PyMySQL 对带 `tzinfo` 的值按字面量写入、不做换算。
"""

from __future__ import annotations

import hashlib
import logging
import secrets
import threading
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal, Protocol, TypedDict

import bcrypt
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.clock import Clock
from app.core.errors import ApiError, ErrorCode
from app.db.engine import Database
from app.db.models import AppUser, UserSession

#: 会话 cookie 名。改它 = 让所有已登录浏览器掉线，不要随手改。
SESSION_COOKIE = "drawrtai_sid"

PASSWORD_MIN_CHARS = 8
PASSWORD_MAX_CHARS = 64
PASSWORD_MAX_BYTES = 72
NICKNAME_MAX_CHARS = 50
EMAIL_MAX_CHARS = 254

#: 登录失败限流：同 IP + 邮箱 5 分钟内 10 次（进程内计数，不落库）。
LOGIN_WINDOW = timedelta(minutes=5)
LOGIN_MAX_FAILURES = 10

#: 会话有效期（滑动）：每次成功的请求都把它推到 now + 7 天。
SESSION_TTL = timedelta(days=7)
#: token 随机字节数；base64url 后 43 个字符，cookie 里就是这个串。
TOKEN_BYTES = 32

#: 注销的确认词：用户必须原样输入它（ADR-0006 §5）。
DELETE_CONFIRMATION = "删除"

logger = logging.getLogger("drawrtai")


class OwnedImages(Protocol):
    """注销账号时要清掉的图片（行 + 文件）；`ImageLibrary` 满足它。

    账号服务不自己写 `image` 表：删图归 `ImageLibrary`，它才是那张表的所有者。
    """

    def delete_all_for_owner(self, owner_id: int) -> int: ...


class CookieKwargs(TypedDict):
    """`Response.set_cookie` 的会话参数。TypedDict 是为了让 mypy 接受 `**kwargs`。"""

    max_age: int
    path: str
    httponly: bool
    samesite: Literal["lax", "strict", "none"]


def cookie_kwargs(ttl: timedelta) -> CookieKwargs:
    """会话 cookie 的统一参数（ADR-0006 §3）。

    HttpOnly：前端脚本读不到 token；SameSite=Lax：挡住跨站 POST（本站没有跨站写操作）。
    不开 Secure：本机 http 也要能登录，部署到 https 时外层再加。
    """

    seconds = max(1, int(ttl.total_seconds()))
    return {
        "max_age": seconds,
        "path": "/",
        "httponly": True,
        "samesite": "lax",
    }


@dataclass(frozen=True, slots=True)
class Account:
    """对外暴露的当前用户快照（不把 ORM 对象透出路由层）。"""

    id: int
    email: str
    nickname: str
    role: str
    status: str
    frozen_reason: str | None = None

    @property
    def frozen(self) -> bool:
        return self.status == "frozen"


def normalize_email(raw: str) -> str:
    """登录标识：去首尾空白、转小写（ADR-0006 §2）。"""

    return raw.strip().lower()


def email_problem(email: str) -> str | None:
    """只做"像不像邮箱"的最小校验：不发验证信，就没有更严的意义。"""

    if not email:
        return "请填写邮箱"
    if len(email) > EMAIL_MAX_CHARS:
        return f"邮箱不能超过 {EMAIL_MAX_CHARS} 个字符"
    local, separator, domain = email.partition("@")
    if not separator or not local or not domain or "@" in domain:
        return "邮箱格式不正确"
    if "." not in domain or domain.startswith(".") or domain.endswith("."):
        return "邮箱格式不正确"
    return None


def nickname_problem(nickname: str) -> str | None:
    stripped = nickname.strip()
    if not stripped:
        return "昵称不能为空"
    if len(stripped) > NICKNAME_MAX_CHARS:
        return f"昵称不能超过 {NICKNAME_MAX_CHARS} 个字符"
    return None


def password_problem(password: str) -> str | None:
    """先看字符数，再看字节数：两条上限都要满足。"""

    if len(password) < PASSWORD_MIN_CHARS:
        return f"密码至少 {PASSWORD_MIN_CHARS} 个字符"
    if len(password) > PASSWORD_MAX_CHARS:
        return f"密码最多 {PASSWORD_MAX_CHARS} 个字符"
    if len(password.encode("utf-8")) > PASSWORD_MAX_BYTES:
        return f"密码太长：UTF-8 编码后最多 {PASSWORD_MAX_BYTES} 字节（中文约 3 字节一个字）"
    return None


def hash_password(password: str, *, rounds: int) -> str:
    """bcrypt 哈希；cost 由 `DRAWRTAI_BCRYPT_ROUNDS` 决定（测试注入 4，生产 12）。"""

    digest: bytes = bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt(rounds))
    return digest.decode("ascii")


def verify_password(password: str, password_hash: str) -> bool:
    """校验密码；哈希损坏/格式不对时当"不匹配"，不把 ValueError 漏出去。"""

    try:
        return bcrypt.checkpw(password.encode("utf-8"), password_hash.encode("ascii"))
    except ValueError:
        return False


def token_digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _to_account(user: AppUser) -> Account:
    return Account(
        id=user.id,
        email=user.email,
        nickname=user.nickname,
        role=user.role,
        status=user.status,
        frozen_reason=user.frozen_reason,
    )


class Accounts:
    """账号与会话服务。线程安全边界：每个方法各自开一个短事务会话。"""

    def __init__(
        self,
        db: Database,
        clock: Clock,
        *,
        bcrypt_rounds: int = 12,
        session_ttl: timedelta = SESSION_TTL,
        cleanup_interval_s: float = 300.0,
        images: OwnedImages,
    ) -> None:
        self._db = db
        self._clock = clock
        self._rounds = bcrypt_rounds
        self._ttl = session_ttl
        self._cleanup_interval_s = cleanup_interval_s
        # 注销要连图片行与文件一起销毁（#49）；只依赖"清掉这个用户名下全部图片"这一个能力。
        self._images = images
        # 限流状态：键是 (ip, 小写邮箱)，值是窗口内的失败时刻。进程内、不落库。
        self._failures: dict[tuple[str, str], deque[datetime]] = {}
        self._failure_lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        #: 未知邮箱时拿来跑一次 bcrypt 的假哈希：让"没这个人"和"密码错"耗时相近。
        self._dummy_hash: str | None = None

    @property
    def session_ttl(self) -> timedelta:
        return self._ttl

    # ---- 生命周期 -------------------------------------------------------------

    def start(self) -> None:
        """启动时先清一次过期会话，再起周期清理线程（ADR-0006 §3）。"""

        self.purge_expired()
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._cleanup_loop, name="session-cleanup", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        thread, self._thread = self._thread, None
        if thread is not None:
            thread.join(timeout=5)

    def _cleanup_loop(self) -> None:
        while not self._stop.wait(self._cleanup_interval_s):
            try:
                self.purge_expired()
            except Exception:  # noqa: BLE001 - 清理线程不能因为一次 DB 抖动就死掉
                logger.exception("session cleanup failed")

    def purge_expired(self) -> int:
        """删掉所有已过期会话；返回删除行数（启动与周期各调一次）。"""

        now = self._clock.now()
        with self._db.session_factory() as session:
            result = session.execute(delete(UserSession).where(UserSession.expires_at <= now))
            session.commit()
            return int(getattr(result, "rowcount", 0) or 0)

    # ---- 注册与登录 -----------------------------------------------------------

    def register(
        self, *, email: str, password: str, nickname: str | None = None
    ) -> tuple[Account, str]:
        """注册成功即登录：返回账号快照与明文 token（只此一次）。"""

        normalized = normalize_email(email)
        problem = email_problem(normalized) or password_problem(password)
        if problem is not None:
            raise ApiError(ErrorCode.E_BAD_REQUEST, problem)

        name = (nickname or "").strip() or normalized.split("@", 1)[0][:NICKNAME_MAX_CHARS]
        name_problem = nickname_problem(name)
        if name_problem is not None:
            raise ApiError(ErrorCode.E_BAD_REQUEST, name_problem)

        now = self._clock.now()
        with self._db.session_factory() as session:
            taken = session.scalar(select(AppUser.id).where(AppUser.email == normalized))
            if taken is not None:
                raise ApiError(ErrorCode.E_EMAIL_TAKEN)
            # 查重之后再算哈希：已存在的邮箱不必白烧一次 bcrypt（cost 12 约 0.3 秒）。
            password_hash = hash_password(password, rounds=self._rounds)
            user = AppUser(
                email=normalized,
                nickname=name,
                password_hash=password_hash,
                created_at=now,
                updated_at=now,
            )
            session.add(user)
            try:
                session.flush()
            except IntegrityError as exc:  # 并发注册同一邮箱：等唯一索引给答案
                session.rollback()
                raise ApiError(ErrorCode.E_EMAIL_TAKEN) from exc
            token = self._create_session(session, user.id, now)
            account = _to_account(user)
            session.commit()
        return account, token

    def login(self, *, email: str, password: str, ip: str) -> tuple[Account, str]:
        """登录。失败统一 `E_LOGIN_FAILED`，不区分"邮箱不存在"与"密码错"。"""

        normalized = normalize_email(email)
        key = (ip, normalized)
        self._check_rate_limit(key)
        with self._db.session_factory() as session:
            user = session.scalar(select(AppUser).where(AppUser.email == normalized))
        # 未知邮箱也跑一次 bcrypt：否则响应耗时能区分"这个人注册过没有"（ADR-0006 §2 的防枚举）。
        password_hash = user.password_hash if user is not None else self._unknown_user_hash()
        if not verify_password(password, password_hash) or user is None:
            self._record_failure(key)
            raise ApiError(ErrorCode.E_LOGIN_FAILED)

        self._clear_failures(key)
        now = self._clock.now()
        with self._db.session_factory() as session:
            stored = session.get(AppUser, user.id)
            if stored is None:  # 并发删除（注销/后台清理）后会话已无归属
                raise ApiError(ErrorCode.E_AUTH_REQUIRED)
            stored.last_login_at = now
            stored.updated_at = now
            token = self._create_session(session, stored.id, now)
            account = _to_account(stored)
            session.commit()
        return account, token

    def _create_session(self, session: Session, user_id: int, now: datetime) -> str:
        token = secrets.token_urlsafe(TOKEN_BYTES)
        session.add(
            UserSession(
                token_hash=token_digest(token),
                user_id=user_id,
                created_at=now,
                last_seen_at=now,
                expires_at=now + self._ttl,
            )
        )
        return token

    # ---- 会话 -----------------------------------------------------------------

    def resolve(self, token: str) -> Account | None:
        """把 cookie 里的 token 换成账号；顺带滑动续期（7 天）。"""

        if not token:
            return None
        digest = token_digest(token)
        now = self._clock.now()
        with self._db.session_factory() as session:
            row = session.scalar(select(UserSession).where(UserSession.token_hash == digest))
            if row is None:
                return None
            if row.expires_at <= now:
                session.delete(row)
                session.commit()
                return None
            row.last_seen_at = now
            row.expires_at = now + self._ttl
            user = session.get(AppUser, row.user_id)
            session.commit()
            if user is None:  # 账号已被硬删：会话行会随 FK 级联消失，这里只兜底
                return None
            return _to_account(user)

    def peek(self, token: str) -> Account | None:
        """把 cookie 里的 token 换成账号，**不**滑动续期（公开读取端点用）。

        公开面（作品详情 / 取图）游客也能读：读一次不该把别人的会话又续 7 天，
        否则「只是看看作品墙」也会无限延长登录态。过期会话按未登录处理。
        """

        if not token:
            return None
        digest = token_digest(token)
        now = self._clock.now()
        with self._db.session_factory() as session:
            row = session.scalar(select(UserSession).where(UserSession.token_hash == digest))
            if row is None or row.expires_at <= now:
                return None
            user = session.get(AppUser, row.user_id)
            return None if user is None else _to_account(user)

    def logout(self, token: str) -> None:
        """登出：删会话行。没带 token / token 已失效时什么也不做（幂等）。"""

        if not token:
            return
        with self._db.session_factory() as session:
            session.execute(
                delete(UserSession).where(UserSession.token_hash == token_digest(token))
            )
            session.commit()

    # ---- 账号资料 -------------------------------------------------------------

    def change_nickname(self, user_id: int, nickname: str) -> Account:
        problem = nickname_problem(nickname)
        if problem is not None:
            raise ApiError(ErrorCode.E_BAD_REQUEST, problem)
        name = nickname.strip()
        now = self._clock.now()
        with self._db.session_factory() as session:
            user = session.get(AppUser, user_id)
            if user is None:
                raise ApiError(ErrorCode.E_AUTH_REQUIRED)
            user.nickname = name
            user.updated_at = now
            account = _to_account(user)
            session.commit()
        return account

    def change_password(
        self, user_id: int, *, current_password: str, new_password: str, keep_token: str
    ) -> None:
        """改密：校验旧密码 → 换哈希 → 删掉该用户**其它**会话（当前这条保留）。"""

        problem = password_problem(new_password)
        if problem is not None:
            raise ApiError(ErrorCode.E_BAD_REQUEST, problem)

        now = self._clock.now()
        with self._db.session_factory() as session:
            user = session.get(AppUser, user_id)
            if user is None:
                raise ApiError(ErrorCode.E_AUTH_REQUIRED)
            if not verify_password(current_password, user.password_hash):
                raise ApiError(ErrorCode.E_LOGIN_FAILED, "当前密码不正确")
            user.password_hash = hash_password(new_password, rounds=self._rounds)
            user.updated_at = now
            session.execute(
                delete(UserSession).where(
                    UserSession.user_id == user_id,
                    UserSession.token_hash != token_digest(keep_token),
                )
            )
            session.commit()

    # ---- 注销 -------------------------------------------------------------

    def delete_account(self, user_id: int, *, password: str, confirmation: str) -> None:
        """注销 = 硬删除：用户行、图片行与文件、会话、消息一起没（ADR-0006 §5）。

        用户明确要求销毁，所以**不做墓碑**。顺序是「先验密码 → 再删图片（行 + 文件）
        → 最后删用户行」：图片行会随用户行级联消失，之后再想删文件就找不到 id 了。
        冻结账号也能注销：不能把人永久困在账号里（ADR-0006 §6）。
        """

        if confirmation.strip() != DELETE_CONFIRMATION:
            raise ApiError(
                ErrorCode.E_BAD_REQUEST, f"请输入「{DELETE_CONFIRMATION}」以确认注销"
            )
        self._require_password(user_id, password)
        self._images.delete_all_for_owner(user_id)
        with self._db.session_factory() as session:
            user = session.get(AppUser, user_id)
            if user is not None:  # 并发注销时可能已经被删掉：结果一样，算成功。
                session.delete(user)
                session.commit()

    def _require_password(self, user_id: int, password: str) -> None:
        with self._db.session_factory() as session:
            user = session.get(AppUser, user_id)
            if user is None:
                raise ApiError(ErrorCode.E_AUTH_REQUIRED)
            if not verify_password(password, user.password_hash):
                raise ApiError(ErrorCode.E_LOGIN_FAILED, "密码不正确")

    # ---- 登录限流 -------------------------------------------------------------

    def _unknown_user_hash(self) -> str:
        """惰性生成一份假哈希：只有"邮箱不存在"的登录才需要它。"""

        with self._failure_lock:
            if self._dummy_hash is None:
                self._dummy_hash = hash_password(secrets.token_urlsafe(16), rounds=self._rounds)
            return self._dummy_hash

    def _check_rate_limit(self, key: tuple[str, str]) -> None:
        now = self._clock.now()
        with self._failure_lock:
            failures = self._failures.get(key)
            if failures is None:
                return
            self._prune(failures, now)
            if not failures:
                # 窗口内已经没有失败记录：把键一起清掉，否则字典只增不删。
                del self._failures[key]
                return
            if len(failures) >= LOGIN_MAX_FAILURES:
                raise ApiError(
                    ErrorCode.E_BAD_REQUEST,
                    "登录失败次数过多，请 5 分钟后再试",
                    http_status=429,
                )

    def _record_failure(self, key: tuple[str, str]) -> None:
        now = self._clock.now()
        with self._failure_lock:
            failures = self._failures.setdefault(key, deque())
            self._prune(failures, now)
            failures.append(now)

    def _clear_failures(self, key: tuple[str, str]) -> None:
        with self._failure_lock:
            self._failures.pop(key, None)

    @staticmethod
    def _prune(failures: deque[datetime], now: datetime) -> None:
        cutoff = now - LOGIN_WINDOW
        while failures and failures[0] <= cutoff:
            failures.popleft()
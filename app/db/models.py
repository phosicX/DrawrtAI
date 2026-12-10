"""SQLAlchemy 2.0 模型（ADR-0006 §1）：v0.2 的四张表。

单一来源：`db/schema.sql` 的**生成段**由 `scripts/gen_schema.py` 从本模块生成，CI 断言两者逐字一致
（`tests/test_db.py`）。运行时应用**永不建表 / 改表**——应用账号只有 DML 权限，缺表就拒绝启动
（见 `app.db.engine`）。

时间：库里所有 `DATETIME(6)` 都是 UTC 的 naive datetime，应用通过 `app.core.clock.Clock` 取值。
MySQL 用 `DATETIME(6)`，SQLite 测试库用 `DATETIME`；MySQL 的
`DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6)` 对 SQLite 不合法，由文件末尾的
`CreateColumn` 编译钩子降级成 `CURRENT_TIMESTAMP`（只影响 SQLite 测试库，生成段仍是 MySQL 方言）。

MySQL 专有细节（`BIGINT UNSIGNED`、`DATETIME(6)`）通过 `with_variant` 表达，SQLite 上退化为
通用类型——测试与真机共享同一套模型，不靠两套 DDL 各自维护。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import (
    CHAR,
    BigInteger,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKeyConstraint,
    Index,
    MetaData,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects import mysql, sqlite
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy.schema import CreateColumn


class Base(DeclarativeBase):
    metadata = MetaData()


#: 自增主键：MySQL 用 BIGINT UNSIGNED，SQLite 必须是 INTEGER 才能当 rowid 别名自增。
PkBigInt = mysql.BIGINT(unsigned=True).with_variant(sqlite.INTEGER, "sqlite")
#: 非主键的 BIGINT UNSIGNED（外键、seed 等）；SQLite 不区分有无符号。
BigIntUnsigned = BigInteger().with_variant(mysql.BIGINT(unsigned=True), "mysql")
SmallIntUnsigned = SmallInteger().with_variant(mysql.SMALLINT(unsigned=True), "mysql")
Timestamp = DateTime().with_variant(mysql.DATETIME(fsp=6), "mysql")

#: MySQL 建表用的存储引擎；生成段里每张表前面的说明直接取类的 docstring（单一来源）。
_MYSQL_ENGINE = "InnoDB"


class AppUser(Base):
    """用户。昵称必填（注册时留空由服务端取邮箱 @ 前部分）。"""

    __tablename__ = "app_user"
    __table_args__ = (
        UniqueConstraint("email", name="uk_app_user_email"),
        CheckConstraint("`role` IN ('user', 'admin')", name="ck_app_user_role"),
        CheckConstraint("status IN ('active', 'frozen')", name="ck_app_user_status"),
        {"mysql_engine": _MYSQL_ENGINE},
    )

    id: Mapped[int] = mapped_column(PkBigInt, primary_key=True, autoincrement=True)
    email: Mapped[str] = mapped_column(
        String(254),
        nullable=False,
        comment="存小写；唯一性由 utf8mb4_0900_ai_ci 保证大小写不敏感",
    )
    nickname: Mapped[str] = mapped_column(String(50), nullable=False)
    password_hash: Mapped[str] = mapped_column(
        String(72), nullable=False, comment="bcrypt，60 字符，留余量"
    )
    role: Mapped[str] = mapped_column(String(16), nullable=False, server_default=text("'user'"))
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default=text("'active'"))
    frozen_reason: Mapped[str | None] = mapped_column(String(200), nullable=True)
    frozen_at: Mapped[datetime | None] = mapped_column(Timestamp, nullable=True)
    last_login_at: Mapped[datetime | None] = mapped_column(Timestamp, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        Timestamp,
        nullable=False,
        server_default=text("CURRENT_TIMESTAMP(6)"),
    )
    updated_at: Mapped[datetime] = mapped_column(
        Timestamp,
        nullable=False,
        server_default=text("CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6)"),
        # MySQL 的 ON UPDATE 保护不经过 ORM 的 UPDATE；SQLite 测试库不认它，所以 ORM 侧
        # onupdate 让 ORM 发出的 UPDATE 也推进这一列（MySQL 上这条是秒精度）。
        # 需要微秒级 updated_at 时由应用显式赋值，不依赖这两个默认值。
        onupdate=func.current_timestamp(),
    )


class UserSession(Base):
    """会话。浏览器持随机 token，这里只存 sha256(token) 的十六进制串（64 字符）。"""

    __tablename__ = "user_session"
    __table_args__ = (
        UniqueConstraint("token_hash", name="uk_user_session_token"),
        Index("ix_user_session_user", "user_id", "expires_at"),
        Index("ix_user_session_expires", "expires_at"),
        ForeignKeyConstraint(
            ["user_id"],
            ["app_user.id"],
            name="fk_user_session_user",
            ondelete="CASCADE",
        ),
        {
            "mysql_engine": _MYSQL_ENGINE,
        },
    )

    id: Mapped[int] = mapped_column(PkBigInt, primary_key=True, autoincrement=True)
    token_hash: Mapped[str] = mapped_column(CHAR(64), nullable=False)
    user_id: Mapped[int] = mapped_column(BigIntUnsigned, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        Timestamp, nullable=False, server_default=text("CURRENT_TIMESTAMP(6)")
    )
    last_seen_at: Mapped[datetime] = mapped_column(
        Timestamp, nullable=False, server_default=text("CURRENT_TIMESTAMP(6)")
    )
    expires_at: Mapped[datetime] = mapped_column(Timestamp, nullable=False)


class Image(Base):
    """图片。只存通过 L2 审核的图；被拦截的图不落库、不落文件。

    过期规则见 ADR-0006 §5：未收藏且 7 天后接口恒 410，14 天后整行硬删。
    """

    __tablename__ = "image"
    __table_args__ = (
        Index("ix_image_owner_created", "owner_id", "created_at"),
        Index("ix_image_owner_fav", "owner_id", "favorited_at"),
        Index("ix_image_task", "task_id"),
        Index("ix_image_created", "created_at"),
        CheckConstraint("mode IN ('normal', 'advanced')", name="ck_image_mode"),
        ForeignKeyConstraint(
            ["owner_id"],
            ["app_user.id"],
            name="fk_image_owner",
            ondelete="CASCADE",
        ),
        {
            "mysql_engine": _MYSQL_ENGINE,
        },
    )

    id: Mapped[int] = mapped_column(PkBigInt, primary_key=True, autoincrement=True)
    owner_id: Mapped[int] = mapped_column(BigIntUnsigned, nullable=False)
    task_id: Mapped[str] = mapped_column(
        CHAR(32),
        nullable=False,
        comment="生成它的任务号（uuid4().hex，非外键；任务本身不落库）",
    )
    ordinal: Mapped[int] = mapped_column(
        SmallIntUnsigned,
        nullable=False,
        comment="该任务内的原始序号（0 起）；被拦截的序号缺席",
    )
    model: Mapped[str] = mapped_column(String(64), nullable=False, comment="模型 id")
    model_name: Mapped[str] = mapped_column(String(120), nullable=False, comment="显示名")
    positive_prompt: Mapped[str] = mapped_column(Text, nullable=False)
    negative_prompt: Mapped[str] = mapped_column(
        Text, nullable=False, comment="用户可见的那份，不含服务端强制负向词"
    )
    steps: Mapped[int] = mapped_column(SmallIntUnsigned, nullable=False)
    cfg: Mapped[float] = mapped_column(Float, nullable=False)
    sampler: Mapped[str] = mapped_column(String(64), nullable=False)
    scheduler: Mapped[str] = mapped_column(String(64), nullable=False)
    denoise: Mapped[float] = mapped_column(Float, nullable=False)
    seed: Mapped[int] = mapped_column(
        BigIntUnsigned, nullable=False, comment="0 .. 2^32-1"
    )
    width: Mapped[int] = mapped_column(SmallIntUnsigned, nullable=False)
    height: Mapped[int] = mapped_column(SmallIntUnsigned, nullable=False)
    mode: Mapped[str] = mapped_column(String(16), nullable=False)
    favorited_at: Mapped[datetime | None] = mapped_column(
        Timestamp, nullable=True, comment="非空 = 已收藏，免于保留期"
    )
    created_at: Mapped[datetime] = mapped_column(
        Timestamp,
        nullable=False,
        server_default=text("CURRENT_TIMESTAMP(6)"),
    )


class Message(Base):
    """消息。只能由账号状态变化（冻结 / 解冻）产生。"""

    __tablename__ = "message"
    __table_args__ = (
        Index("ix_message_user_created", "user_id", "created_at"),
        Index("ix_message_user_read", "user_id", "read_at"),
        CheckConstraint("kind IN ('frozen', 'unfrozen')", name="ck_message_kind"),
        ForeignKeyConstraint(
            ["user_id"],
            ["app_user.id"],
            name="fk_message_user",
            ondelete="CASCADE",
        ),
        {
            "mysql_engine": _MYSQL_ENGINE,
        },
    )

    id: Mapped[int] = mapped_column(PkBigInt, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(BigIntUnsigned, nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    body: Mapped[str] = mapped_column(String(500), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        Timestamp, nullable=False, server_default=text("CURRENT_TIMESTAMP(6)")
    )
    read_at: Mapped[datetime | None] = mapped_column(Timestamp, nullable=True)


@compiles(CreateColumn, "sqlite")
def _sqlite_timestamp_defaults(element: Any, compiler: Any, **kw: Any) -> str:
    """SQLite 不认 `CURRENT_TIMESTAMP(6)` / `ON UPDATE ...`：只在测试库 DDL 里降级。

    MySQL 生成段仍是完整的 `DATETIME(6) DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE ...`；
    这里改的是 `Base.metadata.create_all()` 编给 SQLite 的那份，让测试库能建表。
    """

    ddl: str = compiler.visit_create_column(element, **kw)
    return ddl.replace(" ON UPDATE CURRENT_TIMESTAMP(6)", "").replace(
        "CURRENT_TIMESTAMP(6)", "CURRENT_TIMESTAMP"
    )
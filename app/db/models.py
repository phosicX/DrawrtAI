"""SQLAlchemy 2.0 模型（ADR-0006 §1 / docs/plans/v0.3-plan.md §2、v0.4-plan.md §2）：当前九张表。

单一来源：`db/schema.sql` 的**生成段**由 `scripts/gen_schema.py` 从本模块生成，CI 断言两者逐字一致
（`tests/test_db.py`）。运行时应用**永不建表 / 改表**——应用账号只有 DML 权限，缺表就拒绝启动
（见 `app.db.engine`）。

v0.3（#69）在此加了三张表与两处改列：`asset` / `submission` / `work`；`image.parent_image_id` /
`image.kind`（超分产物，ADR-0008）；`message.submission_id` / `message.work_id` 与 `work_review`
消息类型（ADR-0006 §7）。已装 v0.2 的库靠 `db/migrations/001-v0.3-gallery.sql` 升级。
v0.4（#105）再加 `lexicon_tag` / `lexicon_meta` 两张词库表，迁移是 `005-lexicon.sql`。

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
    JSON,
    BigInteger,
    Boolean,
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
    `kind=upscale` 的图是超分产物（ADR-0008）：`parent_image_id` 指向源图，源图 1:0..1 产物。
    """

    __tablename__ = "image"
    __table_args__ = (
        UniqueConstraint("parent_image_id", name="uk_image_parent"),
        Index("ix_image_owner_created", "owner_id", "created_at"),
        Index("ix_image_owner_fav", "owner_id", "favorited_at"),
        Index("ix_image_task", "task_id"),
        Index("ix_image_created", "created_at"),
        CheckConstraint("mode IN ('normal', 'advanced')", name="ck_image_mode"),
        CheckConstraint("kind IN ('normal', 'upscale')", name="ck_image_kind"),
        ForeignKeyConstraint(
            ["parent_image_id"],
            ["image.id"],
            name="fk_image_parent",
            ondelete="SET NULL",
        ),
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
    kind: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        server_default=text("'normal'"),
        comment="normal = 生成的图；upscale = 超分产物（ADR-0008）",
    )
    parent_image_id: Mapped[int | None] = mapped_column(
        BigIntUnsigned,
        nullable=True,
        comment="超分产物的源图；来源图删除后置空。UNIQUE 保证源图最多一份产物",
    )
    favorited_at: Mapped[datetime | None] = mapped_column(
        Timestamp, nullable=True, comment="非空 = 已收藏，免于保留期"
    )
    created_at: Mapped[datetime] = mapped_column(
        Timestamp,
        nullable=False,
        server_default=text("CURRENT_TIMESTAMP(6)"),
    )


class Asset(Base):
    """资产：用户标记为"可再次使用"的自产图（ADR-0007 §2）。永久保留，移出只摘标记、不删图。"""

    __tablename__ = "asset"
    __table_args__ = (
        UniqueConstraint("owner_id", "image_id", name="uk_asset_owner_image"),
        Index("ix_asset_owner_removed", "owner_id", "removed_at"),
        ForeignKeyConstraint(
            ["owner_id"],
            ["app_user.id"],
            name="fk_asset_owner",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["image_id"],
            ["image.id"],
            name="fk_asset_image",
            ondelete="CASCADE",
        ),
        {
            "mysql_engine": _MYSQL_ENGINE,
        },
    )

    id: Mapped[int] = mapped_column(PkBigInt, primary_key=True, autoincrement=True)
    owner_id: Mapped[int] = mapped_column(BigIntUnsigned, nullable=False)
    image_id: Mapped[int] = mapped_column(BigIntUnsigned, nullable=False)
    # `created_at` 是**本次**加入资产的时间：移出后重新加入会刷新它，首次加入时间不保留。
    # 列名沿用 #69 的建表（改列名要新迁移）；对外字段叫 `added_at`，语义以 docs/api.md §5.1 为准。
    created_at: Mapped[datetime] = mapped_column(
        Timestamp,
        nullable=False,
        server_default=text("CURRENT_TIMESTAMP(6)"),
    )
    removed_at: Mapped[datetime | None] = mapped_column(
        Timestamp, nullable=True, comment="NULL = 在资产里；非空 = 已移出（只摘标记）"
    )


class Submission(Base):
    """投稿：一张资产 + 标题 / 描述 / 是否隐藏提示词（ADR-0007 §3）。

    状态机见 ADR-0007 §4；`review_image_path` 是审阅副本的图，通过时 move 到作品目录，
    全程不缩放、不重编码（审批面 = 公开面 = 留存面）。

    后面的「元数据快照」列与 `work` 同形：**投稿时**就从源图抄一份，审批页只认这份，
    不回头读 `image`（ADR-0007 §3 "元数据快照写进记录"）。隐藏提示词时正负提示词写 NULL，
    不是"存着不返回"——审批面因此也看不到它。
    """

    __tablename__ = "submission"
    __table_args__ = (
        Index("ix_submission_owner_created", "owner_id", "created_at"),
        Index("ix_submission_status_created", "status", "created_at"),
        CheckConstraint(
            "status IN ('pending', 'approved', 'rejected', 'withdrawn', 'offline')",
            name="ck_submission_status",
        ),
        ForeignKeyConstraint(
            ["owner_id"],
            ["app_user.id"],
            name="fk_submission_owner",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["asset_id"],
            ["asset.id"],
            name="fk_submission_asset",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["image_id"],
            ["image.id"],
            name="fk_submission_image",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["reviewed_by"],
            ["app_user.id"],
            name="fk_submission_reviewer",
            ondelete="SET NULL",
        ),
        {
            "mysql_engine": _MYSQL_ENGINE,
        },
    )

    id: Mapped[int] = mapped_column(PkBigInt, primary_key=True, autoincrement=True)
    owner_id: Mapped[int] = mapped_column(BigIntUnsigned, nullable=False)
    asset_id: Mapped[int] = mapped_column(BigIntUnsigned, nullable=False)
    image_id: Mapped[int] = mapped_column(BigIntUnsigned, nullable=False)
    title: Mapped[str] = mapped_column(String(40), nullable=False)
    description: Mapped[str | None] = mapped_column(String(300), nullable=True)
    hide_prompt: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        server_default=text("0"),
        comment="1 = 通过后作品行不存正负提示词（ADR-0007 §6）",
    )
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, server_default=text("'pending'")
    )
    attempt_no: Mapped[int] = mapped_column(
        SmallIntUnsigned,
        nullable=False,
        server_default=text("1"),
        comment="该资产第几次投稿（累计被拒 3 次后锁定）",
    )
    review_image_path: Mapped[str | None] = mapped_column(
        String(300),
        nullable=True,
        comment="审阅副本路径；通过时 move 到作品目录，是同一份字节",
    )
    # ---- 元数据快照：投稿时一次定下（ADR-0007 §3）----
    model: Mapped[str] = mapped_column(String(64), nullable=False)
    model_name: Mapped[str] = mapped_column(String(120), nullable=False)
    positive_prompt: Mapped[str | None] = mapped_column(
        Text, nullable=True, comment="hide_prompt=1 时写 NULL，快照里不留"
    )
    negative_prompt: Mapped[str | None] = mapped_column(Text, nullable=True)
    steps: Mapped[int] = mapped_column(SmallIntUnsigned, nullable=False)
    cfg: Mapped[float] = mapped_column(Float, nullable=False)
    sampler: Mapped[str] = mapped_column(String(64), nullable=False)
    scheduler: Mapped[str] = mapped_column(String(64), nullable=False)
    denoise: Mapped[float] = mapped_column(Float, nullable=False)
    seed: Mapped[int] = mapped_column(BigIntUnsigned, nullable=False)
    width: Mapped[int] = mapped_column(SmallIntUnsigned, nullable=False)
    height: Mapped[int] = mapped_column(SmallIntUnsigned, nullable=False)
    source_created_at: Mapped[datetime] = mapped_column(
        Timestamp, nullable=False, comment="源图的生成时间（详情页展示用）"
    )
    created_at: Mapped[datetime] = mapped_column(
        Timestamp,
        nullable=False,
        server_default=text("CURRENT_TIMESTAMP(6)"),
    )
    reviewed_at: Mapped[datetime | None] = mapped_column(Timestamp, nullable=True)
    reviewed_by: Mapped[int | None] = mapped_column(BigIntUnsigned, nullable=True)
    reason: Mapped[str | None] = mapped_column(
        String(200), nullable=True, comment="拒绝 / 强制下架理由，必填由服务层保证"
    )
    work_id: Mapped[int | None] = mapped_column(
        BigIntUnsigned,
        nullable=True,
        comment="通过后指向 work.id；与 work.submission_id 互为反向指针（不加外键，避免循环）",
    )
    text_degraded: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        server_default=text("0"),
        comment="1 = 投稿时云端复核不可用（只过了本地闸），审批页必须标出（ADR-0007 §3）",
    )


class Work(Base):
    """作品：通过审批后的公开快照（ADR-0007 §6/§7）。源图删除、过期、作者注销都不影响它。

    `hide_prompt=1` 时 `positive_prompt` / `negative_prompt` 为 NULL——连后台都不存（ADR-0007 §6）；
    这是"结构上允许为空"的唯一理由，正常作品两列必有值。
    """

    __tablename__ = "work"
    __table_args__ = (
        Index("ix_work_approved", "approved_at"),
        Index("ix_work_owner_approved", "owner_id", "approved_at"),
        ForeignKeyConstraint(
            ["submission_id"],
            ["submission.id"],
            name="fk_work_submission",
            ondelete="SET NULL",
        ),
        ForeignKeyConstraint(
            ["owner_id"],
            ["app_user.id"],
            name="fk_work_owner",
            ondelete="SET NULL",
        ),
        {
            "mysql_engine": _MYSQL_ENGINE,
        },
    )

    id: Mapped[int] = mapped_column(PkBigInt, primary_key=True, autoincrement=True)
    submission_id: Mapped[int | None] = mapped_column(
        BigIntUnsigned, nullable=True, comment="投稿删除（注销）后置空，作品必须活下来"
    )
    owner_id: Mapped[int | None] = mapped_column(
        BigIntUnsigned, nullable=True, comment="作者注销后置空，对外显示「已注销」"
    )
    author_nickname: Mapped[str] = mapped_column(
        String(50), nullable=False, comment="通过时的昵称快照"
    )
    title: Mapped[str] = mapped_column(String(40), nullable=False)
    description: Mapped[str | None] = mapped_column(String(300), nullable=True)
    hide_prompt: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("0"), comment="1 = 提示词从未入库"
    )
    model: Mapped[str] = mapped_column(String(64), nullable=False)
    model_name: Mapped[str] = mapped_column(String(120), nullable=False)
    positive_prompt: Mapped[str | None] = mapped_column(
        Text, nullable=True, comment="hide_prompt=1 时为 NULL，不是「存着不返回」"
    )
    negative_prompt: Mapped[str | None] = mapped_column(Text, nullable=True)
    steps: Mapped[int] = mapped_column(SmallIntUnsigned, nullable=False)
    cfg: Mapped[float] = mapped_column(Float, nullable=False)
    sampler: Mapped[str] = mapped_column(String(64), nullable=False)
    scheduler: Mapped[str] = mapped_column(String(64), nullable=False)
    denoise: Mapped[float] = mapped_column(Float, nullable=False)
    seed: Mapped[int] = mapped_column(BigIntUnsigned, nullable=False)
    width: Mapped[int] = mapped_column(SmallIntUnsigned, nullable=False)
    height: Mapped[int] = mapped_column(SmallIntUnsigned, nullable=False)
    source_created_at: Mapped[datetime] = mapped_column(
        Timestamp, nullable=False, comment="源图的生成时间（详情页展示用）"
    )
    image_path: Mapped[str] = mapped_column(
        String(300), nullable=False, comment="公开副本路径（var/works/<id>.webp）；没有下载端点"
    )
    approved_at: Mapped[datetime] = mapped_column(Timestamp, nullable=False)
    reviewed_by_nickname: Mapped[str | None] = mapped_column(
        String(50), nullable=True, comment="审批人昵称快照（#86）；迁移前通过的作品为 NULL"
    )
    offline_at: Mapped[datetime | None] = mapped_column(Timestamp, nullable=True)
    offline_reason: Mapped[str | None] = mapped_column(String(200), nullable=True)
    offline_by_nickname: Mapped[str | None] = mapped_column(
        String(50), nullable=True, comment="下架人昵称快照（#90）；迁移前下架的作品为 NULL"
    )


class Message(Base):
    """消息。账号状态变化（冻结 / 解冻）与投稿审批结果（`work_review`）自动产生。"""

    __tablename__ = "message"
    __table_args__ = (
        Index("ix_message_user_created", "user_id", "created_at"),
        Index("ix_message_user_read", "user_id", "read_at"),
        CheckConstraint(
            "kind IN ('frozen', 'unfrozen', 'work_review')", name="ck_message_kind"
        ),
        ForeignKeyConstraint(
            ["user_id"],
            ["app_user.id"],
            name="fk_message_user",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["submission_id"],
            ["submission.id"],
            name="fk_message_submission",
            ondelete="SET NULL",
        ),
        ForeignKeyConstraint(
            ["work_id"],
            ["work.id"],
            name="fk_message_work",
            ondelete="SET NULL",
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
    submission_id: Mapped[int | None] = mapped_column(
        BigIntUnsigned,
        nullable=True,
        comment="审批结果消息关联的投稿；其余消息为空",
    )
    work_id: Mapped[int | None] = mapped_column(
        BigIntUnsigned,
        nullable=True,
        comment="审批通过 / 下架后关联的作品；被拒绝的投稿没有作品，为空",
    )


class LexiconTag(Base):
    """词库词条（#105）：运行时真源；管理员可新增、编辑、软删（ADR-0009 §2 决定 9–11）。

    `id` 是 `en` 派生的稳定 slug，编辑 `en` 不改 id；`en` 在 MySQL 的 utf8mb4_0900_ai_ci
    排序规则下大小写不敏感唯一。`deleted_at` 非空表示软删，
    读接口只返回 `deleted_at` 为空的启用词条。
    `*_by` 指向管理员账号并 `ON DELETE SET NULL`，昵称快照列让账号注销后仍能追溯是谁做的。
    """

    __tablename__ = "lexicon_tag"
    __table_args__ = (
        UniqueConstraint("en", name="uk_lexicon_tag_en"),
        Index("ix_lexicon_tag_category_deleted", "category", "deleted_at"),
        CheckConstraint(
            "category IN ('style', 'artist', 'composition', 'camera', 'lighting', "
            "'base', 'body', 'pose', 'expression', 'hair', 'face', 'clothing', "
            "'accessory', 'environment', 'weather', 'props', 'negative', 'extra', 'text')",
            name="ck_lexicon_tag_category",
        ),
        ForeignKeyConstraint(
            ["created_by"],
            ["app_user.id"],
            name="fk_lexicon_tag_created_by",
            ondelete="SET NULL",
        ),
        ForeignKeyConstraint(
            ["updated_by"],
            ["app_user.id"],
            name="fk_lexicon_tag_updated_by",
            ondelete="SET NULL",
        ),
        ForeignKeyConstraint(
            ["deleted_by"],
            ["app_user.id"],
            name="fk_lexicon_tag_deleted_by",
            ondelete="SET NULL",
        ),
        {"mysql_engine": _MYSQL_ENGINE},
    )

    id: Mapped[str] = mapped_column(
        String(255),
        primary_key=True,
        comment="en 派生的稳定 slug；冲突加后缀，编辑 en 不改 id",
    )
    category: Mapped[str] = mapped_column(String(32), nullable=False)
    en: Mapped[str] = mapped_column(
        String(200),
        nullable=False,
        comment="英文写法；MySQL utf8mb4_0900_ai_ci 保证大小写不敏感唯一",
    )
    zh: Mapped[str] = mapped_column(String(200), nullable=False)
    aliases_zh: Mapped[list[str] | None] = mapped_column(
        JSON,
        nullable=True,
        comment="中文检索别名 JSON 数组；只参与检索，不作为可选词条",
    )
    created_by: Mapped[int | None] = mapped_column(BigIntUnsigned, nullable=True)
    created_by_nickname: Mapped[str] = mapped_column(
        String(50),
        nullable=False,
        comment="创建者昵称快照；seed 导入记 'seed'",
    )
    created_at: Mapped[datetime] = mapped_column(
        Timestamp,
        nullable=False,
        server_default=text("CURRENT_TIMESTAMP(6)"),
    )
    updated_by: Mapped[int | None] = mapped_column(BigIntUnsigned, nullable=True)
    updated_by_nickname: Mapped[str] = mapped_column(
        String(50),
        nullable=False,
        comment="最后修改者昵称快照（软删也算一次修改）",
    )
    updated_at: Mapped[datetime] = mapped_column(
        Timestamp,
        nullable=False,
        server_default=text("CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6)"),
        onupdate=func.current_timestamp(),
    )
    deleted_at: Mapped[datetime | None] = mapped_column(Timestamp, nullable=True)
    deleted_by: Mapped[int | None] = mapped_column(BigIntUnsigned, nullable=True)
    deleted_by_nickname: Mapped[str | None] = mapped_column(String(50), nullable=True)


class LexiconMeta(Base):
    """词库版本（#105）：单行 `id=1`，管理员每次写入与非空 seed 导入各递增一次。"""

    __tablename__ = "lexicon_meta"
    __table_args__ = (
        CheckConstraint("id = 1", name="ck_lexicon_meta_singleton"),
        {"mysql_engine": _MYSQL_ENGINE},
    )

    id: Mapped[int] = mapped_column(SmallIntUnsigned, primary_key=True, autoincrement=False)
    version: Mapped[int] = mapped_column(
        BigIntUnsigned,
        nullable=False,
        server_default=text("0"),
        comment="每次成功写入（增 / 改 / 软删 / 非空 seed 导入）递增",
    )
    updated_at: Mapped[datetime] = mapped_column(
        Timestamp,
        nullable=False,
        server_default=text("CURRENT_TIMESTAMP(6)"),
        onupdate=func.current_timestamp(),
    )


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

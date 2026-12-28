"""数据库引擎、连接口径与启动校验（ADR-0006 §1 / §5）。

三条硬约束，都在这里落地：

1. **应用不建表**：`Database.start()` 只做"连得上 + 九张表在 + 结构与模型一致（列 / 索引）"校验，
   缺表或旧库结构不全就抛出可读错误，由 `Runtime.start()` 让服务拒绝启动。建表是运维执行
   `db/schema.sql` 的事（应用账号没有 DDL）。
2. **连接口径**：MySQL 每个连接 `SET time_zone = '+00:00'`（本机 MySQL 默认是 SYSTEM/+08:00，
   不设会把默认时间写成北京时间）；SQLite 每个连接 `PRAGMA foreign_keys=ON`（默认关闭，
   不设的话级联删除在测试里静默失效）、`busy_timeout` 与 WAL（worker 与图片清理线程会
   并发写同一个文件）。
3. **测试与生产同一个模型**：测试用 SQLite 文件库（每个测试一个临时文件），不需要 MySQL 服务；
   引擎按 URL 自动选择连接口径。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import create_engine, event, inspect
from sqlalchemy.engine import Engine
from sqlalchemy.engine.url import URL, make_url
from sqlalchemy.exc import ArgumentError, SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.db.models import Base

#: 启动校验的"表在"清单；九张表缺一不可（ADR-0006 §1 + docs/plans/v0.3-plan.md §2 + v0.4 §2）。
#: 顺序与 `scripts/gen_schema.py` 的生成顺序一致：被引用的表在前。
REQUIRED_TABLES: tuple[str, ...] = (
    "app_user",
    "user_session",
    "image",
    "asset",
    "submission",
    "work",
    "message",
    "lexicon_tag",
    "lexicon_meta",
)

#: SQLite 写锁等待上限：worker（queue.py）与图片清理线程（images.py）会并发写同一个文件，
#: 拿不到写锁时等待重试而不是立刻 `database is locked`。
SQLITE_BUSY_TIMEOUT_MS = 5000

#: 只接受这两种后端：SQLite 是 ADR-0006 §1 指定的**测试**后端，MySQL 是运行库。
#: 不在代码里按环境硬拦 SQLite——测试要和运行库走同一条启动 / 连接口径；
#: 运行库用什么由 `.env` 决定，`.env.example` 只给 MySQL。
_SUPPORTED_BACKENDS = frozenset({"sqlite", "mysql"})


class DatabaseStartupError(RuntimeError):
    """数据库不可用 / 缺表 / 配置缺失：启动必须失败，不留"半可用"状态。"""


def parse_database_url(raw: str | None) -> URL:
    """解析并校验 `DATABASE_URL`。

    缺失、语法错误、`sqlite://` 内存库、非 PyMySQL 的 MySQL 驱动、以及其它后端都直接拒绝——
    这些错误必须在启动时暴露，而不是等第一个请求 500。错误信息不回显 URL（其中可能带密码）。
    """

    text = (raw or "").strip()
    if not text:
        raise DatabaseStartupError(
            "缺少 DATABASE_URL：数据库未配置，服务拒绝启动。"
            "请照 .env.example 填 mysql+pymysql://<应用账号>:<密码>@<主机>:3306/drawrtai?charset=utf8mb4"
        )
    try:
        url = make_url(text)
    except (ArgumentError, ValueError) as exc:
        raise DatabaseStartupError(
            f"DATABASE_URL 非法（{type(exc).__name__}），服务拒绝启动。"
            "格式示例见 .env.example。"
        ) from exc

    backend = url.get_backend_name()
    if backend not in _SUPPORTED_BACKENDS:
        raise DatabaseStartupError(
            f"DATABASE_URL 的后端 {backend!r} 不受支持：只接受 MySQL（运行库）"
            "与 SQLite 文件库（测试）。服务拒绝启动。"
        )
    if backend == "sqlite":
        if not url.database or url.database == ":memory:":
            raise DatabaseStartupError(
                "SQLite 只用于测试且必须是文件库（ADR-0006 §1）："
                "内存库无法跨线程共享，也不能验证外键级联。服务拒绝启动。"
            )
    elif url.drivername != "mysql+pymysql":
        # `mysql://` 会去找未安装的 MySQLdb，`mysql+mysqldb://` 同理：给出明确写法，不静默改写。
        raise DatabaseStartupError(
            f"DATABASE_URL 的驱动 {url.drivername!r} 不受支持：请写成 "
            "mysql+pymysql://（格式见 .env.example）。服务拒绝启动。"
        )
    return url


def build_engine(settings: Settings) -> Engine:
    """按 `DATABASE_URL` 建引擎，并挂上"每个新连接都要跑"的口径。"""

    url = parse_database_url(settings.database_url)
    backend = url.get_backend_name()
    connect_args: dict[str, Any] = {}
    if backend == "sqlite":
        # worker 线程与 FastAPI 线程池都会用同一个引擎；连接本身不跨线程共享。
        # timeout=0：不依赖 pysqlite 默认的 5 秒，等锁只认下面 PRAGMA 设的值——
        # 配置被删掉时测试必须变红，而不是被驱动默认值兜住。
        connect_args.update({"check_same_thread": False, "timeout": 0})
    engine = create_engine(url, connect_args=connect_args)
    event.listen(
        engine,
        "connect",
        lambda dbapi_connection, _record: apply_connection_defaults(
            backend, dbapi_connection.cursor()
        ),
    )
    return engine


def apply_connection_defaults(backend: str, cursor: Any) -> None:
    """连接建立后立即执行的会话级设置；拆出来是为了能在无数据库的 CI 里单测。"""

    try:
        if backend == "sqlite":
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.execute(f"PRAGMA busy_timeout={SQLITE_BUSY_TIMEOUT_MS}")
            cursor.execute("PRAGMA journal_mode=WAL")
        else:
            # ADR-0006 §5：本机 MySQL 的 session 时区是 SYSTEM（+08:00），必须显式设 UTC。
            cursor.execute("SET time_zone = '+00:00'")
    finally:
        cursor.close()


def _schema_gaps(connection: Any) -> tuple[list[str], list[str]]:
    """对照模型检查九张表的结构，返回 (缺表, 缺列/索引的可读描述)。

    光看"表在"不够：`CREATE TABLE IF NOT EXISTS` 不会给旧库补列 / 补索引，
    缺 `image.ordinal` 的库能正常启动，直到 T3 第一次 INSERT 才 1054。启动时就拒绝。
    """

    inspector = inspect(connection)
    existing_tables = set(inspector.get_table_names())
    missing_tables = [name for name in REQUIRED_TABLES if name not in existing_tables]

    drift: list[str] = []
    for name in REQUIRED_TABLES:
        if name in missing_tables:
            continue
        table = Base.metadata.tables[name]
        actual_columns = {column["name"] for column in inspector.get_columns(name)}
        actual_indexes = {str(index["name"]) for index in inspector.get_indexes(name)}
        missing_columns = sorted({column.name for column in table.columns} - actual_columns)
        missing_indexes = sorted(
            {index.name for index in table.indexes if index.name} - actual_indexes
        )
        if missing_columns:
            drift.append(f"{name} 缺列 {'、'.join(missing_columns)}")
        if missing_indexes:
            drift.append(f"{name} 缺索引 {'、'.join(missing_indexes)}")
    return missing_tables, drift


@dataclass(slots=True)
class Database:
    """进程级数据库句柄：启动时校验、给后续票提供 `engine` / `session_factory`。"""

    settings: Settings
    _engine: Engine | None = field(default=None, init=False, repr=False)
    _session_factory: sessionmaker[Session] | None = field(default=None, init=False, repr=False)

    def start(self) -> None:
        """建引擎并确认"连得上 + 九张表在 + 结构与模型一致"，否则抛 `DatabaseStartupError`。"""

        engine = build_engine(self.settings)
        try:
            with engine.connect() as connection:
                missing_tables, drift = _schema_gaps(connection)
        except SQLAlchemyError as exc:
            engine.dispose()
            # 只报异常类型与驱动给出的原因；不拼接 URL（可能含密码）。
            raise DatabaseStartupError(
                f"数据库不可用（{type(exc).__name__}）：{exc}。"
                "请确认数据库服务已启动、DATABASE_URL 正确；服务拒绝启动。"
            ) from exc
        if missing_tables:
            engine.dispose()
            names = "、".join(missing_tables)
            raise DatabaseStartupError(
                f"数据库缺表：{names}。请先以 root 执行 db/schema.sql，然后重启服务"
                "（应用账号只有 DML 权限，应用永不建表）；服务拒绝启动。"
            )
        if drift:
            engine.dispose()
            problems = "；".join(drift)
            raise DatabaseStartupError(
                f"数据库结构与模型不一致：{problems}。"
                "请按 db/schema.sql 的说明重建（v0.2 开发期：DROP DATABASE drawrtai; 后重跑；"
                "发布后执行 db/migrations/ 下对应脚本）；服务拒绝启动。"
            )
        self._engine = engine
        self._session_factory = sessionmaker(bind=engine, expire_on_commit=False)

    @property
    def engine(self) -> Engine:
        if self._engine is None:
            raise RuntimeError("数据库尚未启动：先调用 Database.start()")
        return self._engine

    @property
    def session_factory(self) -> sessionmaker[Session]:
        if self._session_factory is None:
            raise RuntimeError("数据库尚未启动：先调用 Database.start()")
        return self._session_factory

    def stop(self) -> None:
        engine, self._engine = self._engine, None
        self._session_factory = None
        if engine is not None:
            engine.dispose()

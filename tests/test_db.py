"""数据库基座（#46）：生成段一致性、启动校验、SQLite 连接口径与并发写。

对应 ADR-0006 §1 / §5 与票面验收：

- `db/schema.sql` 的生成段必须与 `app/db/models.py` 逐字一致（生成器 `--check`）；
- 缺 `DATABASE_URL` / URL 非法 / 连不上 / 缺表 → 启动失败，且应用不建表；
- 测试库是 `tmp_path` 下的 SQLite **文件**库，连接开外键；worker 与清理线程并发写不锁死；
- 时钟可注入，后续保留期 / 会话过期测试不读系统时钟。
"""

from __future__ import annotations

import os
import threading
import time
from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import inspect, text

from app.core.clock import FrozenClock, SystemClock
from app.core.config import Settings
from app.db.engine import (
    REQUIRED_TABLES,
    SQLITE_BUSY_TIMEOUT_MS,
    Database,
    DatabaseStartupError,
    apply_connection_defaults,
    build_engine,
    parse_database_url,
)
from app.db.models import Base
from app.main import create_app
from scripts import gen_schema
from tests.helpers import sqlite_database_url


class _FakeCursor:
    """记录连接建立后执行的会话级设置；不连真库也能验 MySQL 的时区口径。"""

    def __init__(self) -> None:
        self.statements: list[str] = []
        self.closed = False

    def execute(self, statement: str) -> None:
        self.statements.append(statement)

    def close(self) -> None:
        self.closed = True


# ---- 建库脚本与模型的一致性 -------------------------------------------------


def test_generated_section_is_byte_for_byte_current() -> None:
    """改了模型却忘了重新生成 schema.sql → CI 直接红（票面验收第 2 条）。"""

    diff = gen_schema.check()
    assert diff == "", diff


def test_generated_section_keeps_the_v020_contract_details() -> None:
    """`ordinal` 与会话的两个索引是 #43 定的契约定；生成器不能把它们弄丢。"""

    generated = gen_schema.render_section()

    for table in REQUIRED_TABLES:
        assert f"CREATE TABLE IF NOT EXISTS {table} (" in generated
    assert "ordinal SMALLINT UNSIGNED NOT NULL" in generated
    assert "KEY ix_user_session_user (user_id, expires_at)" in generated
    assert "KEY ix_user_session_expires (expires_at)" in generated
    # MySQL 方言的时间精度与 ON UPDATE 不能因为 SQLite 测试库而丢掉。
    assert "updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6)" in generated
    assert "ON UPDATE CURRENT_TIMESTAMP(6)" in generated


def test_generated_section_keeps_the_v030_contract_details() -> None:
    """v0.3 的结构约定（#69）：超分父子指针、消息的审批列与 `work_review`、三张新表。"""

    generated = gen_schema.render_section()

    # 源图 1:0..1 产物靠唯一索引兜底；源图被硬删后指针置空（ADR-0008 决定 3）。
    assert "CONSTRAINT uk_image_parent UNIQUE (parent_image_id)" in generated
    assert (
        "CONSTRAINT fk_image_parent FOREIGN KEY (parent_image_id) REFERENCES image (id) "
        "ON DELETE SET NULL" in generated
    )
    assert "CONSTRAINT ck_image_kind CHECK (kind IN ('normal', 'upscale'))" in generated
    assert "kind VARCHAR(16) NOT NULL" in generated
    # 消息多一个类型与两个跳转列；body 不承载 id（ADR-0006 §7 / ADR-0007 §8）。
    assert (
        "CONSTRAINT ck_message_kind CHECK (kind IN ('frozen', 'unfrozen', 'work_review'))"
        in generated
    )
    assert "submission_id BIGINT UNSIGNED" in generated
    assert "work_id BIGINT UNSIGNED" in generated
    # 新表的外键语义：注销级联删投稿，作品活下来。
    assert (
        "CONSTRAINT fk_work_submission FOREIGN KEY (submission_id) "
        "REFERENCES submission (id) ON DELETE SET NULL" in generated
    )
    assert (
        "CONSTRAINT fk_work_owner FOREIGN KEY (owner_id) REFERENCES app_user (id) "
        "ON DELETE SET NULL" in generated
    )


def test_generated_section_keeps_the_v040_lexicon_contract() -> None:
    """#105：词条表外键快照 / 白名单 CHECK / 大小写不敏感唯一索引与版本单行约束。"""

    generated = gen_schema.render_section()

    assert "CREATE TABLE IF NOT EXISTS lexicon_tag (" in generated
    assert "aliases_zh JSON" in generated
    assert "CONSTRAINT uk_lexicon_tag_en UNIQUE (en)" in generated
    assert "CONSTRAINT ck_lexicon_tag_category CHECK (category IN (" in generated
    assert (
        "CONSTRAINT fk_lexicon_tag_created_by FOREIGN KEY (created_by) "
        "REFERENCES app_user (id) ON DELETE SET NULL" in generated
    )
    assert (
        "CONSTRAINT fk_lexicon_tag_updated_by FOREIGN KEY (updated_by) "
        "REFERENCES app_user (id) ON DELETE SET NULL" in generated
    )
    assert (
        "CONSTRAINT fk_lexicon_tag_deleted_by FOREIGN KEY (deleted_by) "
        "REFERENCES app_user (id) ON DELETE SET NULL" in generated
    )
    assert "KEY ix_lexicon_tag_category_deleted (category, deleted_at)" in generated
    assert "CREATE TABLE IF NOT EXISTS lexicon_meta (" in generated
    assert "CONSTRAINT ck_lexicon_meta_singleton CHECK (id = 1)" in generated


def test_hidden_prompt_works_allow_null_prompts_structurally() -> None:
    """AC：勾选隐藏提示词的作品，正负提示词列在**结构上**可空（ADR-0007 §6）。"""

    work = Base.metadata.tables["work"]

    assert work.c.positive_prompt.nullable is True
    assert work.c.negative_prompt.nullable is True
    # 其余元数据是作品详情要展示的，不能跟着变成可空。
    assert work.c.model.nullable is False
    assert work.c.seed.nullable is False


def test_submission_carries_the_metadata_snapshot() -> None:
    """ADR-0007 §3：审阅副本 = 展示图 + **元数据快照**，快照在投稿时就落库。"""

    submission = Base.metadata.tables["submission"]

    for column in (
        "model",
        "model_name",
        "positive_prompt",
        "negative_prompt",
        "steps",
        "cfg",
        "sampler",
        "scheduler",
        "denoise",
        "seed",
        "width",
        "height",
        "source_created_at",
    ):
        assert column in submission.c, f"submission 缺快照列 {column}"
    # 隐藏提示词时写 NULL，不是"存着不返回"；其余快照列仍必须是 NOT NULL。
    assert submission.c.positive_prompt.nullable is True
    assert submission.c.negative_prompt.nullable is True
    assert submission.c.steps.nullable is False
    assert submission.c.source_created_at.nullable is False


def test_manual_and_generated_sections_are_both_present() -> None:
    """手工段（建库 / 账号 / 授权 / USE）不能被生成器吃掉。"""

    document = gen_schema.SCHEMA_PATH.read_text(encoding="utf-8")

    assert "CREATE DATABASE IF NOT EXISTS drawrtai" in document
    assert "CREATE USER IF NOT EXISTS 'drawrtai_app'@'localhost'" in document
    assert "GRANT SELECT, INSERT, UPDATE, DELETE ON drawrtai.*" in document
    assert "USE drawrtai;" in document
    assert document.index(gen_schema.BEGIN_MARKER) < document.index(gen_schema.END_MARKER)


def test_models_cover_exactly_the_required_tables() -> None:
    assert {table.name for table in Base.metadata.tables.values()} == set(REQUIRED_TABLES)
    assert {table.name for table in Base.metadata.sorted_tables} == set(REQUIRED_TABLES)


def test_new_tables_refuse_startup_when_absent(settings: Settings) -> None:
    """AC：启动校验清单包含 v0.4 新表，缺表时按既有方式拒绝启动。"""

    engine = build_engine(settings)
    try:
        with engine.begin() as connection:
            connection.execute(text("DROP TABLE work"))
            connection.execute(text("DROP TABLE submission"))
            connection.execute(text("DROP TABLE asset"))
            connection.execute(text("DROP TABLE lexicon_tag"))
            connection.execute(text("DROP TABLE lexicon_meta"))
    finally:
        engine.dispose()

    with pytest.raises(DatabaseStartupError) as exc_info:
        Database(settings).start()

    message = str(exc_info.value)
    assert "asset" in message
    assert "submission" in message
    assert "work" in message
    assert "lexicon_tag" in message
    assert "lexicon_meta" in message
    assert "db/schema.sql" in message
    assert "拒绝启动" in message


# ---- DATABASE_URL 与启动校验 ------------------------------------------------


def test_settings_reads_database_url_from_env() -> None:
    configured = Settings.from_env(
        {"DATABASE_URL": "sqlite+pysqlite:///C:/tmp/drawrtai-test.sqlite3"}
    )
    assert configured.database_url == "sqlite+pysqlite:///C:/tmp/drawrtai-test.sqlite3"
    assert Settings.from_env({}).database_url is None


def test_mysql_url_requires_the_pymysql_driver() -> None:
    """`mysql://` 会去找未安装的 MySQLdb：启动时给出明确写法，不静默改写。"""

    with pytest.raises(DatabaseStartupError, match="mysql\\+pymysql"):
        parse_database_url("mysql://drawrtai_app:pw@127.0.0.1:3306/drawrtai")
    assert (
        parse_database_url(
            "mysql+pymysql://drawrtai_app:pw@127.0.0.1:3306/drawrtai"
        ).get_driver_name()
        == "pymysql"
    )


def test_missing_database_url_refuses_startup() -> None:
    database = Database(Settings(database_url=None))
    with pytest.raises(DatabaseStartupError, match="DATABASE_URL"):
        database.start()


@pytest.mark.parametrize(
    "url",
    [
        "not a url",
        "postgresql+psycopg://user:pw@127.0.0.1:5432/drawrtai",
        "sqlite+pysqlite:///:memory:",
    ],
)
def test_invalid_database_url_refuses_startup(url: str) -> None:
    database = Database(Settings(database_url=url))
    with pytest.raises(DatabaseStartupError):
        database.start()


def test_unreachable_database_refuses_startup(tmp_path: Path) -> None:
    missing = tmp_path / "no-such-dir" / "drawrtai.sqlite3"
    database = Database(Settings(database_url=f"sqlite+pysqlite:///{missing.as_posix()}"))

    with pytest.raises(DatabaseStartupError, match="数据库不可用"):
        database.start()


def test_missing_tables_refuse_startup_and_the_app_creates_nothing(tmp_path: Path) -> None:
    """应用账号没有 DDL 权限：缺表只报"请先执行 db/schema.sql"，自己绝不建表。"""

    url = sqlite_database_url(tmp_path)
    database = Database(Settings(database_url=url))

    with pytest.raises(DatabaseStartupError) as exc_info:
        database.start()

    message = str(exc_info.value)
    for table in REQUIRED_TABLES:
        assert table in message
    assert "db/schema.sql" in message
    assert "拒绝启动" in message

    engine = build_engine(Settings(database_url=url))
    try:
        with engine.connect() as connection:
            assert inspect(connection).get_table_names() == []
    finally:
        engine.dispose()


def test_app_refuses_to_start_when_database_is_not_configured(settings: Settings) -> None:
    """走完整 lifespan：缺 DATABASE_URL 时服务起不来，而不是页面能开、请求全 500。"""

    broken = replace(settings, database_url=None)
    with pytest.raises(RuntimeError, match="DATABASE_URL"), TestClient(create_app(broken)):
        pass


# ---- 连接口径 ---------------------------------------------------------------


def test_mysql_connections_set_utc_time_zone() -> None:
    """ADR-0006 §5：本机 MySQL 的 session 时区是 SYSTEM（+08:00），连接后必须显式设 UTC。"""

    cursor = _FakeCursor()
    apply_connection_defaults("mysql", cursor)

    assert cursor.statements == ["SET time_zone = '+00:00'"]
    assert cursor.closed is True


def test_sqlite_connections_enable_foreign_keys_and_wal() -> None:
    """SQLite 默认关外键；worker 与清理线程并发写同一个文件需要 busy_timeout。"""

    cursor = _FakeCursor()
    apply_connection_defaults("sqlite", cursor)

    assert "PRAGMA foreign_keys=ON" in cursor.statements
    assert "PRAGMA journal_mode=WAL" in cursor.statements
    assert f"PRAGMA busy_timeout={SQLITE_BUSY_TIMEOUT_MS}" in cursor.statements
    assert cursor.closed is True


def test_test_database_connection_has_the_expected_pragmas(settings: Settings) -> None:
    engine = build_engine(settings)
    try:
        with engine.connect() as connection:
            assert connection.exec_driver_sql("PRAGMA foreign_keys").scalar() == 1
            assert connection.exec_driver_sql("PRAGMA journal_mode").scalar().lower() == "wal"
            assert (
                connection.exec_driver_sql("PRAGMA busy_timeout").scalar()
                == SQLITE_BUSY_TIMEOUT_MS
            )
    finally:
        engine.dispose()


def test_a_fresh_database_is_switched_to_wal(settings: Settings, tmp_path: Path) -> None:
    """WAL 会写进库文件，容易被 fixture 的既有状态掩盖；这里用一个全新的空文件验。"""

    fresh = Settings(database_url=sqlite_database_url(tmp_path, filename="fresh.sqlite3"))
    engine = build_engine(fresh)
    try:
        with engine.connect() as connection:
            assert connection.exec_driver_sql("PRAGMA journal_mode").scalar().lower() == "wal"
    finally:
        engine.dispose()


def test_busy_timeout_waits_out_a_short_writer_lock(settings: Settings) -> None:
    """另一个写者持锁 0.2 秒时，本连接必须等它而不是立刻 `database is locked`。

    驱动的 `timeout` 被显式设成 0（见 `build_engine`），所以这条**只**由
    `PRAGMA busy_timeout` 兜住；把那一行删掉，这里就会红。
    """

    engine = build_engine(settings)
    holding = threading.Event()

    def hold_write_lock() -> None:
        with engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO app_user (email, nickname, password_hash) "
                    "VALUES ('lock-holder@example.com', 'h', 'h')"
                )
            )
            holding.set()
            time.sleep(0.2)

    holder = threading.Thread(target=hold_write_lock)
    holder.start()
    try:
        assert holding.wait(timeout=10), "持锁线程没有就绪"
        with engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO app_user (email, nickname, password_hash) "
                    "VALUES ('lock-waiter@example.com', 'w', 'h')"
                )
            )
    finally:
        holder.join(timeout=10)
        engine.dispose()
    assert not holder.is_alive()


@pytest.mark.skipif(
    not os.environ.get("DRAWRTAI_TEST_MYSQL_URL"),
    reason="真机 MySQL 验收：设 DRAWRTAI_TEST_MYSQL_URL 后运行（CI 没有 MySQL）",
)
def test_real_mysql_session_time_zone_is_utc() -> None:
    """ADR §5 的 T1 验收：连上真 MySQL 后 `@@session.time_zone` 必须是 `+00:00`。

    运行方式（phosicX）：先设 `DRAWRTAI_TEST_MYSQL_URL`，再跑
    `pytest tests/test_db.py -k mysql`（CI 没有 MySQL，这条自动 skip）。
    """

    engine = build_engine(Settings(database_url=os.environ["DRAWRTAI_TEST_MYSQL_URL"]))
    try:
        with engine.connect() as connection:
            assert connection.exec_driver_sql("SELECT @@session.time_zone").scalar() == "+00:00"
    finally:
        engine.dispose()


def test_foreign_keys_cascade_in_the_test_database(settings: Settings) -> None:
    """PRAGMA 真开了：删用户会级联删会话（SQLite 默认关外键时这条会静默失败）。"""

    engine = build_engine(settings)
    try:
        with engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO app_user (email, nickname, password_hash) "
                    "VALUES (:email, :nickname, :password_hash)"
                ),
                {"email": "cascade@example.com", "nickname": "c", "password_hash": "h"},
            )
            user_id = connection.execute(
                text("SELECT id FROM app_user WHERE email = :email"),
                {"email": "cascade@example.com"},
            ).scalar_one()
            connection.execute(
                text(
                    "INSERT INTO user_session (token_hash, user_id, expires_at) "
                    "VALUES (:token_hash, :user_id, :expires_at)"
                ),
                {
                    "token_hash": "a" * 64,
                    "user_id": user_id,
                    "expires_at": "2026-12-24 00:00:00",
                },
            )

        with engine.begin() as connection:
            connection.execute(
                text("DELETE FROM app_user WHERE id = :user_id"), {"user_id": user_id}
            )
            assert (
                connection.execute(text("SELECT COUNT(*) FROM user_session")).scalar_one() == 0
            )
    finally:
        engine.dispose()


def test_schema_drift_refuses_startup(settings: Settings) -> None:
    """旧库缺列 / 缺索引时必须拒绝启动，而不是等到第一次写才 1054。"""

    engine = build_engine(settings)
    try:
        with engine.begin() as connection:
            connection.execute(text("ALTER TABLE image DROP COLUMN ordinal"))
            connection.execute(text("DROP INDEX ix_user_session_expires"))
    finally:
        engine.dispose()

    with pytest.raises(DatabaseStartupError) as exc_info:
        Database(settings).start()

    message = str(exc_info.value)
    assert "image 缺列 ordinal" in message
    assert "user_session 缺索引 ix_user_session_expires" in message
    assert "db/schema.sql" in message
    assert "拒绝启动" in message


def test_database_start_exposes_engine_and_sessions(settings: Settings) -> None:
    database = Database(settings)
    database.start()
    try:
        assert database.engine.dialect.name == "sqlite"
        with database.session_factory() as session:
            assert session.execute(text("SELECT 1")).scalar_one() == 1
    finally:
        database.stop()


def test_worker_and_cleanup_threads_do_not_hit_database_is_locked(settings: Settings) -> None:
    """票面验收第 5 条：并发写同一个 SQLite 文件，连续 20 轮不得出现 database is locked。

    T1 还没把 DB 写进 `queue.py` 的 worker 与 `images.py` 的清理线程（T3/T4 才写图片行）；
    这里用同名线程跑它们将来的写模式：**每次操作一个短事务**，不跨 HTTP 调用，各做 10 次，
    重复 20 轮。`busy_timeout` 必须让写锁排队而不是立刻报错。
    """

    engine = build_engine(settings)
    failures: list[Exception] = []
    transactions = 10

    def writer(slot: str) -> None:
        try:
            for index in range(transactions):
                with engine.begin() as connection:
                    connection.execute(
                        text(
                            "INSERT INTO app_user (email, nickname, password_hash) "
                            "VALUES (:email, :nickname, :password_hash)"
                        ),
                        {
                            "email": f"{slot}-{index}@example.com",
                            "nickname": slot,
                            "password_hash": "h",
                        },
                    )
                time.sleep(0.001)
        except Exception as exc:  # noqa: BLE001 - 测试要原样收走线程里的任何失败
            failures.append(exc)

    try:
        for round_no in range(20):
            threads = [
                threading.Thread(
                    target=writer, args=(f"r{round_no}-worker",), name="drawrtai-worker"
                ),
                threading.Thread(
                    target=writer, args=(f"r{round_no}-gc",), name="drawrtai-image-gc"
                ),
            ]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=30)
            assert all(not thread.is_alive() for thread in threads), "写线程超时未结束"
            assert failures == [], failures
    finally:
        engine.dispose()


# ---- 可注入时钟 -------------------------------------------------------------


def test_system_clock_returns_naive_utc() -> None:
    now = SystemClock().now()
    expected = datetime.now(UTC).replace(tzinfo=None)
    assert now.tzinfo is None
    assert abs((expected - now).total_seconds()) < 5


def test_frozen_clock_only_moves_when_advanced() -> None:
    clock = FrozenClock(datetime(2026, 12, 24, 12, 0, 0))
    start = clock.now()

    clock.advance(3600)

    assert clock.now() - start == timedelta(hours=1)
    assert clock.now().tzinfo is None


def test_frozen_clock_normalizes_aware_input_to_naive_utc() -> None:
    clock = FrozenClock(datetime(2026, 1, 1, 8, 0, tzinfo=timezone(timedelta(hours=8))))
    assert clock.now() == datetime(2026, 1, 1, 0, 0)
    assert clock.now().tzinfo is None


def test_runtime_exposes_the_injected_clock(settings: Settings) -> None:
    """注入点真的接上了：后续会话 / 保留期测试从 `runtime.settings.clock` 取 now。"""

    clock = FrozenClock(datetime(2026, 12, 24, 12, 0, 0))
    app = create_app(replace(settings, clock=clock))
    assert app.state.runtime.settings.clock is clock

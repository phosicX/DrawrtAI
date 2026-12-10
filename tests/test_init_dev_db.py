"""`scripts/init_dev_db.py` 的行为：造出来的库结构与模型一致，且不会静默毁掉本地数据。"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from scripts import init_dev_db

EXPECTED_TABLES = {"app_user", "user_session", "image", "message"}


@contextmanager
def _connect(path: Path) -> Iterator[sqlite3.Connection]:
    connection = sqlite3.connect(path)
    try:
        yield connection
    finally:
        connection.close()


def _tables(path: Path) -> set[str]:
    with _connect(path) as connection:
        rows = connection.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    # create_all 会在 SQLite 上自动造 sqlite_sequence（AUTOINCREMENT 的记账表）。
    return {row[0] for row in rows} - {"sqlite_sequence"}


def _insert_user(path: Path, email: str) -> None:
    with _connect(path) as connection:
        connection.execute(
            "INSERT INTO app_user (email, nickname, password_hash) VALUES (?, 'n', 'h')",
            (email,),
        )
        connection.commit()


def _user_count(path: Path) -> int:
    with _connect(path) as connection:
        return int(connection.execute("SELECT COUNT(*) FROM app_user").fetchone()[0])


def test_creates_exactly_the_four_tables(tmp_path: Path) -> None:
    target = tmp_path / "dev.sqlite3"

    assert init_dev_db.main(["--path", str(target)]) == 0

    assert _tables(target) == EXPECTED_TABLES


def test_refuses_to_overwrite_without_force(tmp_path: Path) -> None:
    target = tmp_path / "dev.sqlite3"
    assert init_dev_db.main(["--path", str(target)]) == 0
    _insert_user(target, "keep-me@example.com")

    assert init_dev_db.main(["--path", str(target)]) == 1

    assert _user_count(target) == 1, "拒绝覆盖时不能动已有数据"


def test_force_rebuilds_from_scratch(tmp_path: Path) -> None:
    target = tmp_path / "dev.sqlite3"
    assert init_dev_db.main(["--path", str(target)]) == 0
    _insert_user(target, "goes-away@example.com")

    assert init_dev_db.main(["--path", str(target), "--force"]) == 0

    assert _tables(target) == EXPECTED_TABLES
    assert _user_count(target) == 0, "--force 要真的重建，而不是在旧库上补表"

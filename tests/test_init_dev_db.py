"""`scripts/init_dev_db.py` 的行为：造出来的库结构与模型一致，且不会静默毁掉本地数据。"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest

from scripts import init_dev_db

#: 故意写字面量、**不**从 `REQUIRED_TABLES` 取：两边同源时，清单本身写错就没人发现。
#: 这里要证明的是"造出来的库正好是这九张"。
EXPECTED_TABLES = {
    "app_user",
    "user_session",
    "image",
    "asset",
    "submission",
    "work",
    "message",
    "lexicon_tag",
    "lexicon_meta",
}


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


def test_creates_exactly_the_nine_tables(tmp_path: Path) -> None:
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


def test_locked_file_is_reported_instead_of_a_traceback(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """后端开着 `--force` 是最常见的用法：要一句可读提示，不能漏 WinError 32。

    真锁只有 Windows 才有（POSIX 允许 unlink 打开中的文件），所以这里直接让 `unlink` 抛
    `PermissionError`——这样 Linux 上的 CI 也覆盖到这条分支，而不是把用例 skip 掉。
    """

    target = tmp_path / "dev.sqlite3"
    assert init_dev_db.main(["--path", str(target)]) == 0

    def _locked(_self: Path, missing_ok: bool = False) -> None:
        raise PermissionError(32, "另一个程序正在使用此文件，进程无法访问。")

    monkeypatch.setattr(Path, "unlink", _locked)

    assert init_dev_db.main(["--path", str(target), "--force"]) == 1

    err = capsys.readouterr().err
    assert "占用" in err
    assert _tables(target) == EXPECTED_TABLES, "删不掉时不能把半截库留下"

"""`scripts/reset_dev_data.py` 的行为：只删该删的，默认不删、默认保留账号。"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from app.core.config import Settings
from app.db.engine import Database
from app.db.models import AppUser, Image, Message, UserSession
from app.services.images import ImageStore
from scripts import reset_dev_data

EMAIL = "reset-test@example.com"


def _seed(settings: Settings) -> int:
    """造一个用户 + 一条会话 + 一张图（含磁盘文件）+ 一条消息；返回图片 id。"""

    db = Database(settings)
    db.start()
    try:
        store = ImageStore(settings)
        with db.session_factory() as session:
            user = AppUser(email=EMAIL, nickname="reset", password_hash="h" * 60)
            session.add(user)
            session.flush()
            session.add(
                UserSession(
                    token_hash="a" * 64,
                    user_id=user.id,
                    expires_at=datetime.now(UTC).replace(tzinfo=None) + timedelta(days=7),
                )
            )
            image = Image(
                owner_id=user.id,
                task_id="b" * 32,
                ordinal=0,
                model="anima",
                model_name="Anima",
                positive_prompt="a cat",
                negative_prompt="",
                steps=20,
                cfg=7.0,
                sampler="euler",
                scheduler="normal",
                denoise=1.0,
                seed=1,
                width=512,
                height=512,
                mode="normal",
            )
            session.add(image)
            session.flush()
            session.add(Message(user_id=user.id, kind="frozen", body="frozen by admin"))
            session.commit()
            image_id = image.id
        store.write_original(image_id, b"\x89PNG fake")
        return image_id
    finally:
        db.stop()


def _open(settings: Settings) -> Database:
    db = Database(settings)
    db.start()
    return db


def test_dry_run_changes_nothing(settings: Settings, capsys: pytest.CaptureFixture[str]) -> None:
    _seed(settings)

    assert reset_dev_data.main([], settings=settings) == 0

    out = capsys.readouterr().out
    assert "dry-run" in out
    db = _open(settings)
    try:
        assert reset_dev_data._counts(db) == {
            "app_user": 1,
            "user_session": 1,
            "image": 1,
            "message": 1,
        }
    finally:
        db.stop()


def test_yes_clears_business_rows_and_files_but_keeps_users(
    settings: Settings, capsys: pytest.CaptureFixture[str]
) -> None:
    image_id = _seed(settings)
    store = ImageStore(settings)
    store.display_path(image_id).parent.mkdir(parents=True, exist_ok=True)
    store.display_path(image_id).write_bytes(b"webp")
    assert store.original_path(image_id).is_file()
    assert store.display_path(image_id).is_file()

    assert reset_dev_data.main(["--yes"], settings=settings) == 0

    assert "kept" in capsys.readouterr().out
    db = _open(settings)
    try:
        assert reset_dev_data._counts(db) == {
            "app_user": 1,
            "user_session": 0,
            "image": 0,
            "message": 0,
        }
    finally:
        db.stop()
    assert not store.original_path(image_id).exists(), "行删了，PNG 原件也要跟着删"
    assert not store.display_path(image_id).exists(), "展示图 WEBP 同样要删"


def test_include_users_clears_accounts_too(settings: Settings) -> None:
    _seed(settings)

    assert reset_dev_data.main(["--yes", "--include-users"], settings=settings) == 0

    db = _open(settings)
    try:
        assert reset_dev_data._counts(db)["app_user"] == 0
    finally:
        db.stop()


def test_refuses_a_remote_database_unless_forced(
    settings: Settings, capsys: pytest.CaptureFixture[str]
) -> None:
    remote = replace(
        settings, database_url="mysql+pymysql://u:p@10.11.12.13:3306/drawrtai"
    )

    assert reset_dev_data.main(["--yes"], settings=remote) == 1

    assert "refused" in capsys.readouterr().err


def test_force_remote_deletes_rows_but_leaves_local_files_alone(
    settings: Settings,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """id 来自远端库，本机 var/ 下的同名文件跟它没关系——不许按 id 去删。"""

    image_id = _seed(settings)
    store = ImageStore(settings)
    monkeypatch.setattr(reset_dev_data, "_host_of", lambda _url: "10.11.12.13")

    assert reset_dev_data.main(["--yes", "--force-remote"], settings=settings) == 0

    capsys.readouterr()
    db = _open(settings)
    try:
        assert reset_dev_data._counts(db)["image"] == 0, "行照删"
    finally:
        db.stop()
    assert store.original_path(image_id).is_file(), "本机文件不该被远端 id 牵连删掉"


def test_refuses_a_malformed_database_url(
    settings: Settings, capsys: pytest.CaptureFixture[str]
) -> None:
    broken = replace(settings, database_url="not-a-url")

    assert reset_dev_data.main(["--yes"], settings=broken) == 1

    assert "连接串" in capsys.readouterr().err


def test_a_busy_file_does_not_abort_the_rest(
    settings: Settings,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    image_id = _seed(settings)
    store = ImageStore(settings)

    def _busy(_image_id: int) -> None:
        raise PermissionError(32, "文件被占用")

    monkeypatch.setattr(store, "remove", _busy)
    monkeypatch.setattr(reset_dev_data, "ImageStore", lambda _settings: store)

    assert reset_dev_data.main(["--yes"], settings=settings) == 0

    captured = capsys.readouterr()
    assert "1 个被占用" in captured.err
    db = _open(settings)
    try:
        assert reset_dev_data._counts(db)["image"] == 0, "文件删不掉也要把行清掉"
    finally:
        db.stop()
    assert store.original_path(image_id).is_file()

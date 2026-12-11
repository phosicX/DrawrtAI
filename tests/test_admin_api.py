"""管理端：用户列表、冻结 / 解冻（#51，ADR-0006 §6）。

守住的点：只有 admin 能进（非 admin 一律 `E_FORBIDDEN`）、冻结必须带原因且不能冻结自己、
冻结会撤销目标用户的全部会话、冻结/解冻各写一条消息、管理响应里没有图片与提示词。
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update

from app.core.config import Settings
from app.core.errors import ApiError, ErrorCode
from app.db.models import AppUser, Image, Message, UserSession
from app.services.accounts import Account
from app.services.admin import create_admin
from scripts import create_admin as create_admin_script
from scripts import init_dev_db
from tests.fake_comfy import FakeComfyServer
from tests.helpers import (
    TEST_EMAIL,
    generate_task,
    image_display_path,
    image_original_path,
    make_client,
    sqlite_database_url,
)

ADMIN_USER_KEYS = {
    "id",
    "email",
    "nickname",
    "role",
    "status",
    "frozen_reason",
    "frozen_at",
    "created_at",
    "last_login_at",
}


def _error_code(response) -> str:
    return str(response.json()["error"]["code"])


def _promote_to_admin(client: TestClient, email: str = TEST_EMAIL) -> None:
    """测试里没有别的办法造 admin（#51 的脚本是给运维用的），直接改库。"""

    with client.app.state.runtime.db.session_factory() as session:
        session.execute(update(AppUser).where(AppUser.email == email).values(role="admin"))
        session.commit()


def _messages(client: TestClient, user_id: int) -> list[Message]:
    with client.app.state.runtime.db.session_factory() as session:
        return list(
            session.scalars(
                select(Message).where(Message.user_id == user_id).order_by(Message.id)
            ).all()
        )


def test_admin_endpoints_reject_anonymous_and_plain_users(
    client: TestClient, anon_client: TestClient
) -> None:
    assert anon_client.get("/api/admin/users").status_code == 401
    assert _error_code(anon_client.get("/api/admin/users")) == "E_AUTH_REQUIRED"
    forbidden = client.get("/api/admin/users")
    assert forbidden.status_code == 403
    assert _error_code(forbidden) == "E_FORBIDDEN"
    assert client.post(
        "/api/admin/users/1/freeze", json={"reason": "看不顺眼"}
    ).status_code == 403


def test_user_list_is_paginated_and_never_leaks_secrets(
    settings: Settings, client: TestClient
) -> None:
    _promote_to_admin(client)
    with make_client(settings, email="second@example.com") as second:
        assert second.get("/api/auth/me").status_code == 200
    with make_client(settings, email="third@example.com") as third:
        assert third.get("/api/auth/me").status_code == 200

    response = client.get("/api/admin/users", params={"page": 1, "page_size": 2})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["total"] == 3
    assert body["page"] == 1
    assert body["page_size"] == 2
    assert set(body["users"][0]) == ADMIN_USER_KEYS
    assert "password" not in response.text.lower()
    assert "prompt" not in response.text.lower()
    # 按注册时间倒序；同一微秒内靠 id 倒序兜底（后注册的在前）。
    assert [user["email"] for user in body["users"]] == [
        "third@example.com",
        "second@example.com",
    ]

    second_page = client.get("/api/admin/users", params={"page": 2, "page_size": 2})
    assert second_page.status_code == 200
    assert [user["email"] for user in second_page.json()["users"]] == [TEST_EMAIL]

    invalid = client.get("/api/admin/users", params={"page": 0})
    assert invalid.status_code == 400
    assert _error_code(invalid) == "E_BAD_REQUEST"
    too_many = client.get("/api/admin/users", params={"page_size": 101})
    assert too_many.status_code == 400
    assert _error_code(too_many) == "E_BAD_REQUEST"


def test_freeze_requires_a_reason_and_cannot_target_self(
    settings: Settings, client: TestClient
) -> None:
    _promote_to_admin(client)
    me = client.get("/api/auth/me").json()["user"]

    blank = client.post(
        f"/api/admin/users/{me['id']}/freeze", json={"reason": "   "}
    )
    assert blank.status_code == 400
    assert _error_code(blank) == "E_BAD_REQUEST"

    too_long = client.post(
        f"/api/admin/users/{me['id']}/freeze", json={"reason": "x" * 201}
    )
    assert too_long.status_code == 400
    assert _error_code(too_long) == "E_BAD_REQUEST"

    self_freeze = client.post(
        f"/api/admin/users/{me['id']}/freeze", json={"reason": "手滑"}
    )
    assert self_freeze.status_code == 400
    assert _error_code(self_freeze) == "E_BAD_REQUEST"
    assert client.post(f"/api/admin/users/{me['id']}/unfreeze").status_code == 400

    missing = client.post("/api/admin/users/999999/freeze", json={"reason": "不存在"})
    assert missing.status_code == 404
    assert _error_code(missing) == "E_NOT_FOUND"


def test_freeze_reason_limit_applies_after_trimming(settings: Settings, client: TestClient) -> None:
    """200 字是"去首尾空白后"的上限：两侧空白不该把合法原因顶成 400。"""

    _promote_to_admin(client)
    with make_client(settings, email="trim@example.com") as victim:
        victim_id = victim.get("/api/auth/me").json()["user"]["id"]
        reason = "  " + "好" * 200 + "  "
        response = client.post(
            f"/api/admin/users/{victim_id}/freeze", json={"reason": reason}
        )
        assert response.status_code == 200, response.text
        assert response.json()["user"]["frozen_reason"] == "好" * 200


def test_freeze_revokes_sessions_writes_a_message_and_keeps_reads(
    settings: Settings, client: TestClient
) -> None:
    victim_email = "victim@example.com"
    with make_client(settings, email=victim_email, password="victim-password-123") as victim:
        victim_id = victim.get("/api/auth/me").json()["user"]["id"]
        _promote_to_admin(client)

        frozen = client.post(
            f"/api/admin/users/{victim_id}/freeze",
            json={"reason": "  发布违规内容  "},
        )
        assert frozen.status_code == 200, frozen.text
        user = frozen.json()["user"]
        assert user["status"] == "frozen"
        assert user["frozen_reason"] == "发布违规内容"  # 去首尾空白
        assert user["frozen_at"] is not None

        # 冻结撤销该用户的全部会话：原来的 cookie 立刻失效。
        assert victim.get("/api/auth/me").status_code == 401
        assert victim.post("/api/auth/login", json={
            "email": victim_email,
            "password": "victim-password-123",
        }).status_code == 200
        # 冻结账号仍能读、仍能登出，只有写被拦：生图、改昵称、改密码都不行。
        frozen_me = victim.get("/api/auth/me").json()["user"]
        assert frozen_me["status"] == "frozen"
        assert frozen_me["frozen_reason"] == "发布违规内容"  # 用户页顶部要显示这句
        assert victim.post("/api/generate", json={"prompt": "a cat"}).status_code == 403
        assert victim.patch("/api/account", json={"nickname": "改名"}).status_code == 403
        assert victim.post(
            "/api/account/password",
            json={"current_password": "victim-password-123", "new_password": "another-123"},
        ).status_code == 403
        assert victim.post("/api/auth/logout").status_code == 204

        frozen_messages = _messages(client, victim_id)
        assert [message.kind for message in frozen_messages] == ["frozen"]
        assert "发布违规内容" in frozen_messages[0].body
        assert frozen_messages[0].read_at is None
        assert len(frozen_messages[0].body) <= 500

        # 再冻一次是坏请求，不产生第二条消息。
        again = client.post(
            f"/api/admin/users/{victim_id}/freeze", json={"reason": "重复"}
        )
        assert again.status_code == 400
        assert len(_messages(client, victim_id)) == 1

        unfrozen = client.post(f"/api/admin/users/{victim_id}/unfreeze")
        assert unfrozen.status_code == 200, unfrozen.text
        user = unfrozen.json()["user"]
        assert user["status"] == "active"
        assert user["frozen_reason"] is None
        assert user["frozen_at"] is None
        assert [message.kind for message in _messages(client, victim_id)] == [
            "frozen",
            "unfrozen",
        ]

        # 解冻后恢复写权限；已在冻结时被撤销的会话不会复活。
        assert victim.post("/api/auth/login", json={
            "email": victim_email,
            "password": "victim-password-123",
        }).status_code == 200
        me = victim.get("/api/auth/me").json()["user"]
        assert me["status"] == "active"
        assert me["frozen_reason"] is None
        assert victim.patch("/api/account", json={"nickname": "解冻后改名"}).status_code == 200

        not_frozen = client.post(f"/api/admin/users/{victim_id}/unfreeze")
        assert not_frozen.status_code == 400
        assert _error_code(not_frozen) == "E_BAD_REQUEST"


def test_frozen_admin_cannot_use_the_admin_api(settings: Settings) -> None:
    """管理员被冻结后也只能读：冻结是账号状态，和角色无关。"""

    with make_client(settings) as client:
        _promote_to_admin(client)
        me = client.get("/api/auth/me").json()["user"]
        with client.app.state.runtime.db.session_factory() as session:
            user = session.get(AppUser, me["id"])
            assert user is not None
            user.status = "frozen"
            user.frozen_reason = "测试"
            session.commit()

        response = client.get("/api/admin/users")
        assert response.status_code == 403
        assert _error_code(response) == "E_ACCOUNT_FROZEN"


def test_frozen_account_can_still_delete_itself(
    settings: Settings, client: TestClient, fake_comfy: FakeComfyServer
) -> None:
    """AC5：冻结只拦写，注销仍可用；注销后用户、图片、会话、消息与文件一起没。"""

    victim_email = "frozen-delete@example.com"
    password = "victim-password-123"
    with make_client(settings, email=victim_email, password=password) as victim:
        task = generate_task(victim, fake_comfy)
        image = task["images"][0]
        victim_id = victim.get("/api/auth/me").json()["user"]["id"]
        assert image_original_path(settings, image["id"]).exists()
        assert image_display_path(settings, image["id"]).exists()

        _promote_to_admin(client)
        frozen = client.post(
            f"/api/admin/users/{victim_id}/freeze", json={"reason": "发布违规内容"}
        )
        assert frozen.status_code == 200, frozen.text
        assert victim.get("/api/auth/me").status_code == 401

        # 冻结账号仍能重新登录（要能看见冻结原因），并且能注销自己。
        login = victim.post(
            "/api/auth/login", json={"email": victim_email, "password": password}
        )
        assert login.status_code == 200, login.text
        assert login.json()["user"]["status"] == "frozen"

        response = victim.post(
            "/api/account/delete",
            json={"password": password, "confirmation": "删除"},
        )
        assert response.status_code == 204, response.text
        assert victim.get("/api/auth/me").status_code == 401

        with client.app.state.runtime.db.session_factory() as session:
            assert session.get(AppUser, victim_id) is None
            assert (
                session.scalars(
                    select(Image).where(Image.owner_id == victim_id)
                ).all()
                == []
            )
            assert (
                session.scalars(
                    select(UserSession).where(UserSession.user_id == victim_id)
                ).all()
                == []
            )
            assert (
                session.scalars(
                    select(Message).where(Message.user_id == victim_id)
                ).all()
                == []
            )

        assert not image_original_path(settings, image["id"]).exists()
        assert not image_display_path(settings, image["id"]).exists()

        again = victim.post(
            "/api/auth/register", json={"email": victim_email, "password": password}
        )
        assert again.status_code == 201, again.text


def test_create_admin_hashes_the_password_and_can_log_in(
    settings: Settings, anon_client: TestClient
) -> None:
    runtime = anon_client.app.state.runtime
    email = "boss@example.com"
    created = create_admin(
        runtime.db,
        runtime.settings.clock,
        email=email.upper(),
        password="boss-password-123",
        nickname="老板",
        bcrypt_rounds=4,
    )
    assert isinstance(created, Account)
    assert created.role == "admin"
    assert created.email == email

    with runtime.db.session_factory() as session:
        row = session.scalar(select(AppUser).where(AppUser.email == email))
        assert row is not None
        assert row.password_hash != "boss-password-123"
        assert row.password_hash.startswith("$2")
        assert row.role == "admin"

    login = anon_client.post(
        "/api/auth/login", json={"email": email, "password": "boss-password-123"}
    )
    assert login.status_code == 200, login.text
    assert login.json()["user"]["role"] == "admin"
    assert login.json()["user"]["nickname"] == "老板"

    with pytest.raises(ApiError) as excinfo:
        create_admin(
            runtime.db,
            runtime.settings.clock,
            email=email,
            password="another-password-123",
            bcrypt_rounds=4,
        )
    assert excinfo.value.code is ErrorCode.E_EMAIL_TAKEN

    # 弱密码与坏邮箱在写库之前就被拒。
    with pytest.raises(ApiError) as weak:
        create_admin(
            runtime.db,
            runtime.settings.clock,
            email="weak@example.com",
            password="short",
            bcrypt_rounds=4,
        )
    assert weak.value.code is ErrorCode.E_BAD_REQUEST


def test_create_admin_script_creates_a_usable_admin(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    database = tmp_path / "dev.sqlite3"
    assert init_dev_db.main(["--path", str(database)]) == 0
    url = sqlite_database_url(tmp_path, filename="dev.sqlite3")

    monkeypatch.setattr(
        create_admin_script.getpass, "getpass", lambda prompt="": "script-password-123"
    )
    # 脚本必须把 DRAWRTAI_BCRYPT_ROUNDS 传给服务层，而不是用写死的默认 12。
    monkeypatch.setenv("DRAWRTAI_BCRYPT_ROUNDS", "4")

    assert (
        create_admin_script.main(
            ["--database-url", url, "--email", "script-admin@example.com"]
        )
        == 0
    )
    out = capsys.readouterr().out
    assert "script-admin@example.com" in out

    with sqlite3.connect(database) as connection:
        row = connection.execute(
            "SELECT role, status, password_hash FROM app_user WHERE email = ?",
            ("script-admin@example.com",),
        ).fetchone()
    assert row is not None
    role, status, password_hash = row
    assert (role, status) == ("admin", "active")
    assert password_hash.startswith("$2b$04$")
    assert password_hash != "script-password-123"

    # 重复邮箱要在写库之前退出，而不是覆盖已有账号。
    duplicate = create_admin_script.main(
        ["--database-url", url, "--email", "script-admin@example.com"]
    )
    assert duplicate == 1
    assert "已经注册" in capsys.readouterr().err


def test_freeze_kicks_every_session_not_only_one(settings: Settings) -> None:
    with make_client(settings) as admin_client:
        _promote_to_admin(admin_client)
        with (
            make_client(settings, email="multi@example.com") as first,
            make_client(settings, email="multi@example.com") as second,
        ):
            victim_id = first.get("/api/auth/me").json()["user"]["id"]
            assert second.get("/api/auth/me").status_code == 200

            response = admin_client.post(
                f"/api/admin/users/{victim_id}/freeze", json={"reason": "多会话"}
            )
            assert response.status_code == 200, response.text
            assert first.get("/api/auth/me").status_code == 401
            assert second.get("/api/auth/me").status_code == 401

            with admin_client.app.state.runtime.db.session_factory() as session:
                left = session.scalars(
                    select(UserSession).where(UserSession.user_id == victim_id)
                ).all()
            assert left == []
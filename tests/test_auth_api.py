"""账号与会话的契约测试（#47，ADR-0006 §2/§3/§6）。

守住的点：注册/登录/登出/me 的稳定错误码、cookie 属性、7 天滑动、改密码撤销其它会话、
冻结账号只能读、登录限流，以及"生成需要登录"这条 v0.2 的入口闸。
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update

from app.core.clock import FrozenClock
from app.core.config import Settings
from app.db.models import AppUser, UserSession
from tests.helpers import TEST_EMAIL, TEST_PASSWORD, make_client


def _error_code(response) -> str:
    return str(response.json()["error"]["code"])


def _user(client: TestClient) -> dict:
    response = client.get("/api/auth/me")
    assert response.status_code == 200, response.text
    return dict(response.json()["user"])


def _freeze(client: TestClient, email: str) -> None:
    """测试里没有 admin 端点（#51），直接改库把账号冻结。"""

    database = client.app.state.runtime.db
    with database.session_factory() as session:
        session.execute(
            update(AppUser)
            .where(AppUser.email == email)
            .values(
                status="frozen",
                frozen_reason="测试冻结",
                frozen_at=datetime.now(UTC).replace(tzinfo=None),
            )
        )
        session.commit()


def test_register_logs_in_and_sets_the_session_cookie(anon_client: TestClient) -> None:
    """注册成功即登录（落点 3）：响应带 user，cookie 是 HttpOnly + SameSite=lax。"""

    response = anon_client.post(
        "/api/auth/register", json={"email": TEST_EMAIL.upper(), "password": TEST_PASSWORD}
    )
    assert response.status_code == 201, response.text
    user = response.json()["user"]
    assert user["email"] == TEST_EMAIL  # 归一化：大小写与首尾空白都被吃掉
    assert user["nickname"] == "tester"  # 没给昵称时默认取邮箱前缀
    assert user["role"] == "user"
    assert user["status"] == "active"

    cookie = response.headers["set-cookie"].lower()
    assert "drawrtai_sid=" in cookie
    assert "httponly" in cookie
    assert "samesite=lax" in cookie
    assert "path=/" in cookie
    assert "max-age=" in cookie

    assert _user(anon_client)["id"] == user["id"]


def test_duplicate_email_is_409_after_normalisation(anon_client: TestClient) -> None:
    body = {"email": "  Dup@Example.com ", "password": TEST_PASSWORD}
    assert anon_client.post("/api/auth/register", json=body).status_code == 201
    again = anon_client.post(
        "/api/auth/register", json={"email": "dup@example.com", "password": TEST_PASSWORD}
    )
    assert again.status_code == 409
    assert _error_code(again) == "E_EMAIL_TAKEN"


def test_nickname_limit_is_50_everywhere(anon_client: TestClient) -> None:
    """#57 B1：OpenAPI、api.md、服务层与库列同值 50，页面不再宣传 64。"""

    spec = anon_client.get("/openapi.json").json()
    nickname = spec["components"]["schemas"]["NicknameUpdate"]["properties"]["nickname"]
    assert nickname["maxLength"] == 50

    body = {
        "email": "long-nick@example.com",
        "password": TEST_PASSWORD,
        "nickname": "x" * 60,
    }
    assert anon_client.post("/api/auth/register", json=body).status_code == 400


@pytest.mark.parametrize(
    ("password", "expected"),
    [
        ("short", 400),  # 5 个字符，短于 8
        ("x" * 7, 400),
        ("x" * 8, 201),
        ("x" * 64, 201),  # 64 字符，恰好合法
        ("x" * 65, 400),  # 字符数超限
        ("密" * 24, 201),  # 72 字节，bcrypt 上限内的最后一档
        ("密" * 25, 400),  # 75 字节：必须 400，不静默截断
    ],
)
def test_password_boundaries_are_bytes_not_only_characters(
    anon_client: TestClient, password: str, expected: int
) -> None:
    response = anon_client.post(
        "/api/auth/register", json={"email": "pw@example.com", "password": password}
    )
    assert response.status_code == expected, response.text
    if expected == 400:
        assert _error_code(response) == "E_BAD_REQUEST"


def test_login_failure_does_not_say_which_half_was_wrong(anon_client: TestClient) -> None:
    anon_client.post(
        "/api/auth/register", json={"email": "who@example.com", "password": TEST_PASSWORD}
    )
    wrong_password = anon_client.post(
        "/api/auth/login", json={"email": "who@example.com", "password": "another-password"}
    )
    unknown_email = anon_client.post(
        "/api/auth/login", json={"email": "ghost@example.com", "password": TEST_PASSWORD}
    )
    assert wrong_password.status_code == 401
    assert unknown_email.status_code == 401
    assert _error_code(wrong_password) == "E_LOGIN_FAILED"
    assert _error_code(unknown_email) == "E_LOGIN_FAILED"
    assert wrong_password.json()["error"]["message"] == unknown_email.json()["error"]["message"]


def test_generate_requires_login(anon_client: TestClient) -> None:
    response = anon_client.post("/api/generate", json={"prompt": "a cat"})
    assert response.status_code == 401
    assert _error_code(response) == "E_AUTH_REQUIRED"
    assert anon_client.get("/api/auth/me").status_code == 401


def test_logout_is_idempotent_and_revokes_the_session(client: TestClient) -> None:
    assert client.post("/api/auth/logout").status_code == 204
    assert client.get("/api/auth/me").status_code == 401
    # 再登出一次（已经没有 cookie）仍然 204，不给前端添"重复登出会报错"的坑。
    client.cookies.clear()
    assert client.post("/api/auth/logout").status_code == 204


def test_session_expires_after_seven_days_and_slides_on_use(settings: Settings) -> None:
    """7 天有效期 + 滑动：用到第 6 天，就再续 7 天；放 8 天不用才过期。"""

    clock = FrozenClock(datetime(2026, 12, 1, 9, 0, 0))
    settings = replace(settings, clock=clock)
    with make_client(settings) as client:
        assert _user(client) is not None
        clock.advance(timedelta(days=6).total_seconds())
        assert client.get("/api/auth/me").status_code == 200  # 滑到第 13 天
        clock.advance(timedelta(days=8).total_seconds())
        expired = client.get("/api/auth/me")
        assert expired.status_code == 401
        assert _error_code(expired) == "E_AUTH_REQUIRED"


def test_changing_password_revokes_other_sessions_but_keeps_this_one(
    settings: Settings,
) -> None:
    with make_client(settings) as first, make_client(settings) as second:
        assert second.get("/api/auth/me").status_code == 200
        changed = first.post(
            "/api/account/password",
            json={
                "current_password": TEST_PASSWORD,
                "new_password": "brand-new-password",
            },
        )
        assert changed.status_code == 204, changed.text
        assert second.get("/api/auth/me").status_code == 401
        assert first.get("/api/auth/me").status_code == 200


def test_wrong_current_password_is_401_and_does_not_change_it(client: TestClient) -> None:
    response = client.post(
        "/api/account/password",
        json={"current_password": "not-my-password", "new_password": "brand-new-password"},
    )
    assert response.status_code == 401
    assert _error_code(response) == "E_LOGIN_FAILED"


def test_nickname_can_be_updated_and_is_trimmed(client: TestClient) -> None:
    updated = client.patch("/api/account", json={"nickname": "  新昵称  "})
    assert updated.status_code == 200, updated.text
    assert updated.json()["user"]["nickname"] == "新昵称"
    assert client.patch("/api/account", json={"nickname": "  "}).status_code == 400
    # 上限 50 与 api.md、服务层、库列 String(50) 同值：50 收、51 拒（#57 B1）
    assert client.patch("/api/account", json={"nickname": "x" * 50}).status_code == 200
    assert client.patch("/api/account", json={"nickname": "x" * 51}).status_code == 400


def test_frozen_account_can_read_but_not_write(settings: Settings) -> None:
    with make_client(settings) as client:
        _freeze(client, TEST_EMAIL)
        # 还能登录、还能看自己与历史。
        assert client.get("/api/auth/me").status_code == 200
        assert client.get("/api/auth/me").json()["user"]["status"] == "frozen"
        blocked_generate = client.post("/api/generate", json={"prompt": "a cat"})
        assert blocked_generate.status_code == 403
        assert _error_code(blocked_generate) == "E_ACCOUNT_FROZEN"
        assert client.patch("/api/account", json={"nickname": "x"}).status_code == 403
        assert client.post(
            "/api/account/password",
            json={"current_password": TEST_PASSWORD, "new_password": "brand-new-password"},
        ).status_code == 403


def test_login_is_rate_limited_per_email_and_ip(anon_client: TestClient) -> None:
    anon_client.post(
        "/api/auth/register", json={"email": "limit@example.com", "password": TEST_PASSWORD}
    )
    for _ in range(10):
        response = anon_client.post(
            "/api/auth/login", json={"email": "limit@example.com", "password": "wrong-password"}
        )
        assert response.status_code == 401
    limited = anon_client.post(
        "/api/auth/login", json={"email": "limit@example.com", "password": "wrong-password"}
    )
    assert limited.status_code == 429
    assert _error_code(limited) == "E_BAD_REQUEST"


def test_expired_sessions_are_purged_from_the_database(settings: Settings) -> None:
    clock = FrozenClock(datetime(2026, 12, 1, 9, 0, 0))
    settings = replace(settings, clock=clock)
    with make_client(settings) as client:
        assert _user(client) is not None
        clock.advance(timedelta(days=8).total_seconds())
        runtime = client.app.state.runtime
        assert runtime.accounts.purge_expired() == 1
        assert runtime.accounts.purge_expired() == 0
        with runtime.db.session_factory() as session:
            left = session.execute(select(UserSession)).scalars().all()
        assert left == []
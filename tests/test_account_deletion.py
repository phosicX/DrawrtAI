"""#49 注销账号：重输密码 + 确认词，然后把用户、图片、文件、会话、消息一起删干净。

接缝同 epic #44：应用 HTTP 行为 + 文件型 SQLite。管理员面（#51）还没实现，
"被冻结后仍能注销"与"消息"这两件事用直接改库 / 插行来搭场景。
"""

from __future__ import annotations

from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import text

from app.core.config import Settings
from app.db.models import Message
from tests.fake_comfy import FakeComfyServer
from tests.helpers import (
    TEST_EMAIL,
    TEST_PASSWORD,
    freeze_user,
    generate_task,
    image_display_path,
    image_original_path,
    make_client,
)


def _me(client: TestClient) -> dict[str, Any]:
    response = client.get("/api/auth/me")
    assert response.status_code == 200, response.text
    return dict(response.json()["user"])


def _add_message(client: TestClient, user_id: int) -> None:
    with client.app.state.runtime.db.session_factory() as session:
        session.add(Message(user_id=user_id, kind="frozen", body="测试冻结"))
        session.commit()


def _count(client: TestClient, table: str) -> int:
    with client.app.state.runtime.db.engine.connect() as connection:
        return int(connection.execute(text(f"SELECT COUNT(*) FROM {table}")).scalar_one())


def _delete_account(client: TestClient, *, password: str = TEST_PASSWORD) -> Any:
    return client.post(
        "/api/account/delete", json={"password": password, "confirmation": "删除"}
    )


def test_deleting_the_account_removes_rows_files_sessions_and_messages(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """AC：删用户行、图片行与文件、会话、消息；之后同邮箱可以重新注册。"""

    with make_client(settings) as client:
        user = _me(client)
        task = generate_task(client, fake_comfy, count=2)
        image_ids = [image["id"] for image in task["images"]]
        _add_message(client, user["id"])
        assert _count(client, "user_session") == 1

        response = _delete_account(client)
        assert response.status_code == 204, response.text

        # 会话与 cookie 一起失效：所有需要登录的端点都回到 401。
        assert client.get("/api/auth/me").status_code == 401
        assert client.get(f"/api/images/{image_ids[0]}").status_code == 401

        for table in ("app_user", "image", "user_session", "message"):
            assert _count(client, table) == 0, table
        for image_id in image_ids:
            assert not image_original_path(settings, image_id).exists()
            assert not image_display_path(settings, image_id).exists()

        # 反悔后重来：同一个邮箱可以再注册（邮箱唯一性只受现存行约束）。
        again = client.post(
            "/api/auth/register", json={"email": TEST_EMAIL, "password": TEST_PASSWORD}
        )
        assert again.status_code == 201, again.text
        assert _me(client)["email"] == TEST_EMAIL


def test_deleting_the_account_needs_the_password_and_the_confirmation_word(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """两道闸：确认词不对 400；密码不对 401；两种情况都不许动账号。"""

    with make_client(settings) as client:
        task = generate_task(client, fake_comfy)
        image = task["images"][0]

        wrong_word = client.post(
            "/api/account/delete",
            json={"password": TEST_PASSWORD, "confirmation": "delete"},
        )
        assert wrong_word.status_code == 400, wrong_word.text
        assert wrong_word.json()["error"]["code"] == "E_BAD_REQUEST"

        wrong_password = _delete_account(client, password="not-my-password")
        assert wrong_password.status_code == 401, wrong_password.text
        assert wrong_password.json()["error"]["code"] == "E_LOGIN_FAILED"

        assert _me(client)["email"] == TEST_EMAIL
        assert _count(client, "app_user") == 1
        assert image_original_path(settings, image["id"]).is_file()
        assert client.get(image["url"]).status_code == 200


def test_frozen_account_can_still_delete_itself(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """ADR-0006 §6：冻结账号只读，但**允许注销**——不能把人永久困在账号里。"""

    with make_client(settings) as client:
        task = generate_task(client, fake_comfy)
        freeze_user(client, TEST_EMAIL)
        assert _me(client)["status"] == "frozen"
        assert client.delete(task["images"][0]["url"]).status_code == 403  # 仍然不能删图

        response = _delete_account(client)
        assert response.status_code == 204, response.text
        assert client.get("/api/auth/me").status_code == 401
        assert _count(client, "app_user") == 0


def test_deleting_the_account_requires_login(anon_client: TestClient) -> None:
    response = anon_client.post(
        "/api/account/delete", json={"password": TEST_PASSWORD, "confirmation": "删除"}
    )
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "E_AUTH_REQUIRED"


def test_deleted_accounts_images_are_gone_for_any_later_session(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """注销后图片文件与行都没了：另一个账号拿同一个 id 也只能 404。"""

    with make_client(settings) as client:
        task = generate_task(client, fake_comfy)
        image = task["images"][0]
        assert _delete_account(client).status_code == 204

    with make_client(settings, email="other@example.com") as other:
        response = other.get(image["url"])
        assert response.status_code == 404
        assert response.json()["error"]["code"] == "E_NOT_FOUND"
"""#86 审批审计：源图删除、审批人注销之后，仍要能回答「谁、何时、为什么」。

接缝与 #74 一致：应用 HTTP 行为 + 文件型 SQLite（ADR-0007 / #67 的 Testing Decisions）。
本票只验收**留痕的寿命**，不动审批行为本身。
"""

from __future__ import annotations

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.config import Settings
from app.db.models import AppUser, Message, Work
from tests.fake_comfy import FakeComfyServer
from tests.helpers import (
    TEST_PASSWORD,
    generate_task,
    make_client,
    promote_to_admin,
)

ADMIN_EMAIL = "audit-reviewer@example.com"


def _admin(settings: Settings):
    context = make_client(settings, email=ADMIN_EMAIL, password=TEST_PASSWORD)
    admin = context.__enter__()
    promote_to_admin(admin, email=ADMIN_EMAIL)
    return context, admin


def _submit_one(client: TestClient, fake_comfy: FakeComfyServer) -> tuple[dict, dict]:
    """生成一张图 → 加入资产 → 投稿；返回 (image, submission)。"""

    task = generate_task(client, fake_comfy, count=1)
    image = task["images"][0]
    asset = client.put(f"/api/assets/{image['id']}")
    assert asset.status_code == 200, asset.text
    response = client.post(
        "/api/submissions",
        json={
            "asset_id": asset.json()["asset"]["id"],
            "title": "审计留痕测试",
            "description": "谁批的",
            "hide_prompt": False,
        },
    )
    assert response.status_code == 201, response.text
    return image, dict(response.json()["submission"])


def _works(client: TestClient) -> list[Work]:
    with client.app.state.runtime.db.session_factory() as session:
        return list(session.scalars(select(Work).order_by(Work.id)).all())


def _messages(client: TestClient, user_id: int) -> list[Message]:
    with client.app.state.runtime.db.session_factory() as session:
        return list(
            session.scalars(
                select(Message).where(Message.user_id == user_id).order_by(Message.id)
            ).all()
        )


def _admin_nickname(client: TestClient) -> str:
    with client.app.state.runtime.db.session_factory() as session:
        row = session.scalar(select(AppUser).where(AppUser.email == ADMIN_EMAIL))
        assert row is not None
        return row.nickname


def _user_id(client: TestClient) -> int:
    return int(client.get("/api/auth/me").json()["user"]["id"])


def test_approval_snapshot_survives_source_image_deletion(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """源图被删（投稿行级联消失）之后，作品仍能回答「谁批的」。"""

    admin_context, admin = _admin(settings)
    try:
        with make_client(settings) as user:
            image, submission = _submit_one(user, fake_comfy)
            approved = admin.post(f"/api/admin/submissions/{submission['id']}/approve")
            assert approved.status_code == 200, approved.text
            nickname = _admin_nickname(admin)

            works = _works(user)
            assert len(works) == 1
            assert works[0].reviewed_by_nickname == nickname

            deleted = user.delete(f"/api/images/{image['id']}")
            assert deleted.status_code == 204, deleted.text

            works = _works(user)
            assert len(works) == 1, "作品必须活下来"
            assert works[0].submission_id is None, "投稿行已被源图级联删除"
            assert works[0].reviewed_by_nickname == nickname, (
                "#86：审批人昵称是快照，不随源图 / 投稿行消失"
            )
    finally:
        admin_context.__exit__(None, None, None)


def test_approval_snapshot_survives_reviewer_account_deletion(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """审批人账号被删之后，作品仍能回答「谁批的」。"""

    admin_context, admin = _admin(settings)
    try:
        with make_client(settings) as user:
            _image, submission = _submit_one(user, fake_comfy)
            approved = admin.post(f"/api/admin/submissions/{submission['id']}/approve")
            assert approved.status_code == 200, approved.text
            nickname = _admin_nickname(admin)

            with user.app.state.runtime.db.session_factory() as session:
                reviewer = session.scalar(select(AppUser).where(AppUser.email == ADMIN_EMAIL))
                assert reviewer is not None
                session.delete(reviewer)
                session.commit()

            works = _works(user)
            assert len(works) == 1
            assert works[0].reviewed_by_nickname == nickname, (
                "#86：审批人注销后，作品行里的昵称快照还在"
            )
    finally:
        admin_context.__exit__(None, None, None)


def test_rejected_message_keeps_who_when_why_after_source_image_deletion(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """被拒的投稿没有作品行：源图删除后，「谁、何时、为什么」只剩那条永久消息。"""

    admin_context, admin = _admin(settings)
    try:
        with make_client(settings) as user:
            image, submission = _submit_one(user, fake_comfy)
            rejected = admin.post(
                f"/api/admin/submissions/{submission['id']}/reject",
                json={"reason": "画面与标题不符"},
            )
            assert rejected.status_code == 200, rejected.text
            nickname = _admin_nickname(admin)

            deleted = user.delete(f"/api/images/{image['id']}")
            assert deleted.status_code == 204, deleted.text
            assert _works(user) == [], "拒绝不产生作品"

            messages = _messages(user, _user_id(user))
            assert [message.kind for message in messages] == ["work_review"]
            body = messages[0].body
            assert nickname in body, "#86：消息正文要写明谁批的"
            assert "UTC" in body, "#86：消息正文要写明时间"
            assert "画面与标题不符" in body, "#86：消息正文要写明理由"
    finally:
        admin_context.__exit__(None, None, None)


def test_approved_message_keeps_who_and_when(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    admin_context, admin = _admin(settings)
    try:
        with make_client(settings) as user:
            _image, submission = _submit_one(user, fake_comfy)
            approved = admin.post(f"/api/admin/submissions/{submission['id']}/approve")
            assert approved.status_code == 200, approved.text

            messages = _messages(user, _user_id(user))
            body = messages[0].body
            assert _admin_nickname(admin) in body
            assert "UTC" in body
    finally:
        admin_context.__exit__(None, None, None)

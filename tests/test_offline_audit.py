"""#90 下架留痕：「谁下架的」与作品同寿命。

#75 的 `offline_at` / `offline_reason` 回答了「何时、为什么」，但「谁」只写在 `work_review`
消息正文里，而消息随作者账号级联删除（ADR-0006 §7）。作品比消息活得久，所以答案必须写在
作品自己身上——与 #86 的 `reviewed_by_nickname` 对称（ADR-0007 §5 / §7）。

接缝：

- HTTP 行为（强制下架 / 作者自下架 / 作者注销）走 `TestClient`，与 #74 / #75 同一套；
- 「留痕的寿命」只能从作品行上验：作者注销之后没有别的读取面（这正是 #86 立的口径）。
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime

from fastapi.testclient import TestClient

from app.core.clock import FrozenClock
from app.core.config import Settings
from app.db.models import Work
from tests.fake_comfy import FakeComfyServer
from tests.helpers import (
    TEST_PASSWORD,
    delete_account,
    generate_task,
    make_client,
    promote_to_admin,
    user_messages,
)

ADMIN_EMAIL = "offline-auditor@example.com"
OFFLINE_MOMENT = datetime(2026, 12, 14, 10, 15, 0)


def _admin(settings: Settings):
    context = make_client(settings, email=ADMIN_EMAIL, password=TEST_PASSWORD)
    admin = context.__enter__()
    promote_to_admin(admin, email=ADMIN_EMAIL)
    return context, admin


def _submit(client: TestClient, fake_comfy: FakeComfyServer, *, title: str) -> dict[str, object]:
    task = generate_task(client, fake_comfy)
    image_id = int(task["images"][0]["id"])
    added = client.put(f"/api/assets/{image_id}")
    assert added.status_code == 200, added.text
    response = client.post(
        "/api/submissions",
        json={
            # #96：投稿认 asset 行主键（卡片 `asset_id`），不是图片 id。
            "asset_id": added.json()["asset"]["asset_id"],
            "title": title,
            "description": "下架留痕测试",
            "hide_prompt": False,
        },
    )
    assert response.status_code == 201, response.text
    return dict(response.json()["submission"])


def _approve(admin: TestClient, submission_id: object) -> dict[str, object]:
    response = admin.post(f"/api/admin/submissions/{submission_id}/approve")
    assert response.status_code == 200, response.text
    return dict(response.json()["submission"])


def _work_row(client: TestClient, work_id: int) -> Work:
    with client.app.state.runtime.db.session_factory() as session:
        row = session.get(Work, work_id)
        assert row is not None
        return row


def _me(client: TestClient) -> dict[str, object]:
    return dict(client.get("/api/auth/me").json()["user"])


def test_forced_offline_records_the_admin_beside_the_work(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """AC：管理员强制下架之后，作品行自己回答「谁下架的」——不靠那条会消失的消息。"""

    admin_context, admin = _admin(settings)
    try:
        with make_client(settings) as author:
            submission = _submit(author, fake_comfy, title="强制下架留痕")
            approved = _approve(admin, submission["id"])
            work_id = int(str(approved["work_id"]))
            nickname = str(_me(admin)["nickname"])

            response = admin.post(
                f"/api/admin/works/{work_id}/offline", json={"reason": "涉及版权"}
            )
            assert response.status_code == 200, response.text
            assert response.json()["work"]["offline_by_nickname"] == nickname

            work = _work_row(author, work_id)
            assert work.offline_at is not None
            assert work.offline_reason == "涉及版权"
            assert work.offline_by_nickname == nickname
    finally:
        admin_context.__exit__(None, None, None)


def test_author_offline_records_the_author_snapshot(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """作者自下架写下架那一刻的作者昵称；下架前该列是 NULL。"""

    admin_context, admin = _admin(settings)
    try:
        with make_client(settings) as author:
            submission = _submit(author, fake_comfy, title="作者自己下架")
            approved = _approve(admin, submission["id"])
            work_id = int(str(approved["work_id"]))
            nickname = str(_me(author)["nickname"])

            assert _work_row(author, work_id).offline_by_nickname is None

            response = author.post(f"/api/works/{work_id}/offline")
            assert response.status_code == 200, response.text
            assert response.json()["work"]["offline_by_nickname"] == nickname

            work = _work_row(author, work_id)
            assert work.offline_by_nickname == nickname

            # 与作品同寿命：作者注销后这行仍答得出「谁」。
            delete_account(author)
            assert _work_row(author, work_id).offline_by_nickname == nickname
    finally:
        admin_context.__exit__(None, None, None)


def test_author_offline_uses_the_nickname_at_action_time(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """作者改过昵称之后自下架：答的是**下架那一刻**的名字，不是通过审批时的旧名。"""

    admin_context, admin = _admin(settings)
    try:
        with make_client(settings) as author:
            submission = _submit(author, fake_comfy, title="改名后下架")
            approved = _approve(admin, submission["id"])
            work_id = int(str(approved["work_id"]))
            approval_name = str(_work_row(author, work_id).author_nickname)

            renamed = author.patch("/api/account", json={"nickname": "下架时的新名字"})
            assert renamed.status_code == 200, renamed.text
            assert author.post(f"/api/works/{work_id}/offline").status_code == 200

            work = _work_row(author, work_id)
            assert work.author_nickname == approval_name, "作者昵称快照仍是审批时的"
            assert work.offline_by_nickname == "下架时的新名字", "下架人取动作那一刻的昵称"
    finally:
        admin_context.__exit__(None, None, None)


def test_offline_actor_survives_author_account_deletion(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """AC：作者注销（通知随之级联删除）之后，作品行仍能回答「谁、何时、为什么下架」。"""

    frozen = replace(settings, clock=FrozenClock(OFFLINE_MOMENT))
    admin_context, admin = _admin(frozen)
    try:
        with make_client(frozen) as author:
            submission = _submit(author, fake_comfy, title="注销后仍可追")
            approved = _approve(admin, submission["id"])
            work_id = int(str(approved["work_id"]))
            admin_nickname = str(_me(admin)["nickname"])
            author_id = int(str(_me(author)["id"]))

            offline = admin.post(
                f"/api/admin/works/{work_id}/offline", json={"reason": "涉及版权"}
            )
            assert offline.status_code == 200, offline.text
            notices = user_messages(author, author_id)
            assert [message.kind for message in notices] == [
                "work_review",
                "work_review",
            ], "通过一条、下架一条"
            assert "下架" in notices[-1].body, "下架会先通知作者"

            delete_account(author)

            work = _work_row(author, work_id)
            assert work.owner_id is None, "作者注销后作品归属置空"
            assert work.offline_at == OFFLINE_MOMENT, "何时"
            assert work.offline_reason == "涉及版权", "为什么"
            assert work.offline_by_nickname == admin_nickname, "AC：谁"
            # 通知随账号级联删除——这正是「答案不能只写在消息里」的理由（ADR-0006 §7）。
            assert user_messages(author, author_id) == []

            # 读的一侧：管理员仍能追溯到同一份快照（作品已下架，公开面 404）。
            detail = admin.get(f"/api/works/{work_id}")
            assert detail.status_code == 200, detail.text
            assert detail.json()["work"]["offline_by_nickname"] == admin_nickname
    finally:
        admin_context.__exit__(None, None, None)

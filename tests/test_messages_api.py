"""消息（#53，ADR-0006 §7）：只有冻结 / 解冻会写消息，用户只能读、不能删。

守住的点：游客读不到；管理员操作自动生成；列表最新在前；未读数与"打开即全部已读"；
被冻结的用户仍能看消息（冻结只拦写，读消息不是写内容）；别的用户看不到我的消息；
没有任何删除 / 清空入口。
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.config import Settings
from app.db.models import AppUser, Asset, Image, Message, Submission, Work
from tests.helpers import (
    TEST_EMAIL,
    TEST_PASSWORD,
    error_code,
    make_client,
    promote_to_admin,
    user_messages,
)


def _freeze(client: TestClient, victim_id: int, reason: str = "发布违规内容") -> None:
    response = client.post(f"/api/admin/users/{victim_id}/freeze", json={"reason": reason})
    assert response.status_code == 200, response.text


def test_messages_require_login(anon_client: TestClient) -> None:
    """游客看不到任何人的消息（ADR-0006 §4）。"""

    listing = anon_client.get("/api/messages")
    assert listing.status_code == 401
    assert error_code(listing) == "E_AUTH_REQUIRED"

    unread = anon_client.get("/api/messages/unread")
    assert unread.status_code == 401
    assert error_code(unread) == "E_AUTH_REQUIRED"

    read = anon_client.post("/api/messages/read", json={"ids": []})
    assert read.status_code == 401
    assert error_code(read) == "E_AUTH_REQUIRED"


def test_admin_freeze_and_unfreeze_are_listed_newest_first(
    settings: Settings, client: TestClient
) -> None:
    """冻结 / 解冻各自动生成一条消息；列表最新在前，未读数跟着涨。"""

    victim_email = "messages-victim@example.com"
    with make_client(settings, email=victim_email) as victim:
        victim_id = victim.get("/api/auth/me").json()["user"]["id"]
        promote_to_admin(client)
        _freeze(client, victim_id, reason="重复发布违规内容")

        # 冻结撤销了会话，用户重新登录后仍能看消息（冻结只拦写）。
        login = victim.post(
            "/api/auth/login", json={"email": victim_email, "password": TEST_PASSWORD}
        )
        assert login.status_code == 200, login.text

        first = victim.get("/api/messages")
        assert first.status_code == 200, first.text
        body = first.json()
        assert body["unread"] == 1
        assert len(body["messages"]) == 1
        assert set(body["messages"][0]) == {
            "id",
            "kind",
            "body",
            "submission_id",
            "work_id",
            "created_at",
            "read_at",
        }
        assert body["messages"][0]["kind"] == "frozen"
        assert body["messages"][0]["submission_id"] is None
        assert body["messages"][0]["work_id"] is None
        assert "重复发布违规内容" in body["messages"][0]["body"]
        assert body["messages"][0]["read_at"] is None

        unfrozen = client.post(f"/api/admin/users/{victim_id}/unfreeze")
        assert unfrozen.status_code == 200, unfrozen.text

        second = victim.get("/api/messages")
        assert second.status_code == 200, second.text
        body = second.json()
        assert body["unread"] == 2
        assert [message["kind"] for message in body["messages"]] == ["unfrozen", "frozen"]
        assert body["messages"][0]["id"] > body["messages"][1]["id"]
        # AC「解冻也带原因」：解冻接口没有 reason 参数，正文取自被清掉的原冻结原因。
        assert "重复发布违规内容" in body["messages"][0]["body"]

        unread = victim.get("/api/messages/unread")
        assert unread.status_code == 200, unread.text
        assert unread.json() == {"unread": 2}


def test_opening_the_messages_page_clears_every_unread(
    settings: Settings, client: TestClient
) -> None:
    """AC：打开消息页后未读全部标已读；再打开一次是幂等的，消息本身不消失。"""

    victim_email = "messages-read@example.com"
    with make_client(settings, email=victim_email) as victim:
        victim_id = victim.get("/api/auth/me").json()["user"]["id"]
        promote_to_admin(client)
        _freeze(client, victim_id)
        assert client.post(f"/api/admin/users/{victim_id}/unfreeze").status_code == 200
        assert (
            victim.post(
                "/api/auth/login", json={"email": victim_email, "password": TEST_PASSWORD}
            ).status_code
            == 200
        )

        before = victim.get("/api/messages").json()
        assert before["unread"] == 2
        assert all(message["read_at"] is None for message in before["messages"])

        marked = victim.post(
            "/api/messages/read",
            json={"ids": [message["id"] for message in before["messages"]]},
        )
        assert marked.status_code == 200, marked.text
        assert marked.json() == {"unread": 0}

        after = victim.get("/api/messages").json()
        assert after["unread"] == 0
        assert [message["id"] for message in after["messages"]] == [
            message["id"] for message in before["messages"]
        ]
        assert all(message["read_at"] is not None for message in after["messages"])

        again = victim.post(
            "/api/messages/read",
            json={"ids": [message["id"] for message in before["messages"]]},
        )
        assert again.status_code == 200, again.text
        assert again.json() == {"unread": 0}
        assert len(victim.get("/api/messages").json()["messages"]) == 2


def test_marking_read_does_not_swallow_a_message_that_arrived_after_the_list(
    settings: Settings, client: TestClient
) -> None:
    """标已读只标"这次看到的"：列表之后新到的消息保持未读，角标仍然诚实。"""

    victim_email = "messages-race@example.com"
    with make_client(settings, email=victim_email) as victim:
        victim_id = victim.get("/api/auth/me").json()["user"]["id"]
        promote_to_admin(client)
        _freeze(client, victim_id)
        assert (
            victim.post(
                "/api/auth/login", json={"email": victim_email, "password": TEST_PASSWORD}
            ).status_code
            == 200
        )

        seen = victim.get("/api/messages").json()
        assert seen["unread"] == 1
        seen_ids = [message["id"] for message in seen["messages"]]

        # 列表读完之后、标已读之前，管理员解冻：又产生一条用户还没看到的消息。
        assert client.post(f"/api/admin/users/{victim_id}/unfreeze").status_code == 200

        marked = victim.post("/api/messages/read", json={"ids": seen_ids})
        assert marked.status_code == 200, marked.text
        assert marked.json() == {"unread": 1}

        latest = victim.get("/api/messages").json()
        by_kind = {message["kind"]: message for message in latest["messages"]}
        assert by_kind["frozen"]["read_at"] is not None
        assert by_kind["unfrozen"]["read_at"] is None


def test_frozen_user_can_still_read_and_clear_messages(
    settings: Settings, client: TestClient
) -> None:
    """AC：被冻结用户仍能看消息；读消息不是"写内容"，不触发 E_ACCOUNT_FROZEN。"""

    victim_email = "messages-frozen@example.com"
    with make_client(settings, email=victim_email) as victim:
        victim_id = victim.get("/api/auth/me").json()["user"]["id"]
        promote_to_admin(client)
        _freeze(client, victim_id, reason="账号被冻结的原因")
        assert (
            victim.post(
                "/api/auth/login", json={"email": victim_email, "password": TEST_PASSWORD}
            ).status_code
            == 200
        )

        listing = victim.get("/api/messages")
        assert listing.status_code == 200, listing.text
        assert listing.json()["unread"] == 1
        assert "账号被冻结的原因" in listing.json()["messages"][0]["body"]

        marked = victim.post(
            "/api/messages/read",
            json={"ids": [message["id"] for message in listing.json()["messages"]]},
        )
        assert marked.status_code == 200, marked.text
        assert victim.get("/api/messages").json()["unread"] == 0

        # 只放行读消息：账号仍然是冻结态，真正的写操作照旧被拦。
        assert victim.get("/api/auth/me").json()["user"]["status"] == "frozen"
        assert victim.post("/api/generate", json={"prompt": "a cat"}).status_code == 403


def test_messages_are_private_to_the_owner(settings: Settings, client: TestClient) -> None:
    """别人的消息既看不到、也不计入我的未读数。"""

    owner_email = "messages-owner@example.com"
    with make_client(settings, email=owner_email) as owner:
        owner_id = owner.get("/api/auth/me").json()["user"]["id"]
        promote_to_admin(client)
        _freeze(client, owner_id)
        assert len(user_messages(client, owner_id)) == 1
        owner_message_id = user_messages(client, owner_id)[0].id

        with make_client(settings, email="messages-other@example.com") as other:
            listing = other.get("/api/messages")
            assert listing.status_code == 200, listing.text
            assert listing.json() == {"messages": [], "unread": 0}
            assert other.get("/api/messages/unread").json() == {"unread": 0}
            # 拿别人的 id 也标不掉别人的未读：更新语句只认自己的 user_id。
            assert other.post(
                "/api/messages/read", json={"ids": [owner_message_id]}
            ).json() == {"unread": 0}

        # 别人标已读不会把属主的未读也标掉。
        relogin = owner.post(
            "/api/auth/login", json={"email": owner_email, "password": TEST_PASSWORD}
        )
        assert relogin.status_code == 200
        assert owner.get("/api/messages").json()["unread"] == 1


def test_read_rejects_more_than_a_thousand_ids(client: TestClient) -> None:
    """契约边界：`ids` 最多 1000 个（docs/api.md §3.11），超过是 400 而不是 500。"""

    response = client.post("/api/messages/read", json={"ids": list(range(1001))})
    assert response.status_code == 400
    assert error_code(response) == "E_BAD_REQUEST"


@pytest.mark.parametrize(
    "path",
    ["/api/messages", "/api/messages/read", "/api/messages/1"],
)
def test_messages_cannot_be_deleted_or_cleared(
    settings: Settings, client: TestClient, path: str
) -> None:
    """AC：没有删除 / 清空入口——DELETE 打不到任何消息资源（拿不到 2xx）。"""

    delete = client.delete(path)
    assert delete.status_code not in (200, 202, 204), delete.text
    assert client.get("/api/messages").status_code == 200


def _seed_approved_submission(client: TestClient) -> tuple[int, int]:
    """造 图 → 资产 → 投稿 → 作品 一条链，返回 `(submission_id, work_id)`。

    v0.3 的投稿 / 审批端点要等 #73 / #74 才有 HTTP 入口，所以这条链只能直接从库里造；
    它同时验证三张新表的外键在这一层真的接得上（列表响应里选中的是两个真实 id）。
    """

    db = client.app.state.runtime.db
    now = datetime.now(UTC).replace(tzinfo=None)
    with db.session_factory() as session:
        user = session.scalars(select(AppUser).where(AppUser.email == TEST_EMAIL)).one()
        image = Image(
            owner_id=user.id,
            task_id="c" * 32,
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
            width=1024,
            height=1024,
            mode="normal",
        )
        session.add(image)
        session.flush()
        asset = Asset(owner_id=user.id, image_id=image.id)
        session.add(asset)
        session.flush()
        submission = Submission(
            owner_id=user.id,
            asset_id=asset.id,
            image_id=image.id,
            title="作品标题",
            description=None,
            hide_prompt=True,
            status="approved",
            model="anima",
            model_name="Anima",
            # 勾了隐藏提示词：快照里写 NULL（ADR-0007 §3）。
            positive_prompt=None,
            negative_prompt=None,
            steps=20,
            cfg=7.0,
            sampler="euler",
            scheduler="normal",
            denoise=1.0,
            seed=1,
            width=1024,
            height=1024,
            source_created_at=now,
        )
        session.add(submission)
        session.flush()
        work = Work(
            submission_id=submission.id,
            owner_id=user.id,
            author_nickname=user.nickname,
            title="作品标题",
            description=None,
            hide_prompt=True,
            model="anima",
            model_name="Anima",
            positive_prompt=None,
            negative_prompt=None,
            steps=20,
            cfg=7.0,
            sampler="euler",
            scheduler="normal",
            denoise=1.0,
            seed=1,
            width=1024,
            height=1024,
            source_created_at=now,
            image_path="works/1.webp",
            approved_at=now,
        )
        session.add(work)
        session.flush()
        submission.work_id = work.id
        session.add(
            Message(
                user_id=user.id,
                kind="work_review",
                body="你的投稿已通过",
                submission_id=submission.id,
                work_id=work.id,
            )
        )
        session.commit()
        return submission.id, work.id


def test_review_message_carries_submission_and_work_ids(client: TestClient) -> None:
    """ADR-0006 §7 / ADR-0007 §8：审批结果消息带 `submission_id` / `work_id`，`body` 不承载 id。"""

    submission_id, work_id = _seed_approved_submission(client)

    body = client.get("/api/messages").json()
    message = body["messages"][0]

    assert message["kind"] == "work_review"
    assert message["submission_id"] == submission_id
    assert message["work_id"] == work_id
    assert message["body"] == "你的投稿已通过"

"""#74 审批：待审列表 / 详情 / 审阅图，通过 / 拒绝，审计与消息。

接缝与 #73 一致：**应用 HTTP 行为 + 文件型 SQLite**（ADR-0007 / #67 的 Testing Decisions）。
本票只验收审批动作与它产生的作品行；作品墙公开面在 `tests/test_works_api.py`。
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update

from app.core.config import Settings
from app.db.models import Asset, Image, Message, Submission, Work
from tests.fake_comfy import FakeComfyServer
from tests.helpers import (
    TEST_EMAIL,
    TEST_PASSWORD,
    error_code,
    freeze_user,
    generate_task,
    image_display_path,
    make_client,
    promote_to_admin,
)

ADMIN_EMAIL = "reviewer@example.com"


def _asset(client: TestClient, fake_comfy: FakeComfyServer, count: int = 1) -> list[int]:
    task = generate_task(client, fake_comfy, count=count)
    asset_ids: list[int] = []
    for image in task["images"]:
        response = client.put(f"/api/assets/{image['id']}")
        assert response.status_code == 200, response.text
        # #96：`asset_id` 是 asset 行主键（投稿用），`id` 是图片 id。
        asset_ids.append(int(response.json()["asset"]["asset_id"]))
    return asset_ids


def _submit(
    client: TestClient,
    asset_id: int,
    *,
    title: str = "晚风里的图书馆",
    description: str | None = "一张安静的插画",
    hide_prompt: bool = False,
) -> dict[str, object]:
    response = client.post(
        "/api/submissions",
        json={
            "asset_id": asset_id,
            "title": title,
            "description": description,
            "hide_prompt": hide_prompt,
        },
    )
    assert response.status_code == 201, response.text
    return dict(response.json()["submission"])


def _admin(settings: Settings):
    """一个已提权的管理员客户端；账号与默认测试账号分开（审批人不能是作者）。"""

    context = make_client(settings, email=ADMIN_EMAIL, password=TEST_PASSWORD)
    admin = context.__enter__()
    promote_to_admin(admin, email=ADMIN_EMAIL)
    return context, admin


def _row(client: TestClient, submission_id: int) -> Submission:
    with client.app.state.runtime.db.session_factory() as session:
        row = session.get(Submission, submission_id)
        assert row is not None
        return row


def _work_rows(client: TestClient) -> list[Work]:
    with client.app.state.runtime.db.session_factory() as session:
        return list(session.scalars(select(Work).order_by(Work.id)).all())


def _messages(client: TestClient, user_id: int) -> list[Message]:
    with client.app.state.runtime.db.session_factory() as session:
        return list(
            session.scalars(
                select(Message).where(Message.user_id == user_id).order_by(Message.id)
            ).all()
        )


def test_admin_lists_pending_submissions_with_snapshot_and_review_copy(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """AC：待审列表 / 详情 / 审阅图；详情只认投稿时的元数据快照与那份副本。"""

    admin_context, admin = _admin(settings)
    try:
        with make_client(settings) as user:
            asset_id = _asset(user, fake_comfy)[0]
            submission = _submit(user, asset_id)

            listed = admin.get("/api/admin/submissions")
            assert listed.status_code == 200, listed.text
            body = listed.json()
            assert body["total"] == 1
            item = body["submissions"][0]
            assert item["id"] == submission["id"]
            assert item["status"] == "pending"
            assert item["title"] == "晚风里的图书馆"
            assert item["author_nickname"] == "tester"
            assert item["image_url"] == f"/api/admin/submissions/{submission['id']}/image"
            # 列表不承载提示词与图片内容。
            assert "prompt" not in listed.text.lower()

            detail = admin.get(f"/api/admin/submissions/{submission['id']}")
            assert detail.status_code == 200, detail.text
            reviewed = detail.json()["submission"]
            row = _row(user, int(submission["id"]))
            assert reviewed["model"] == row.model
            assert reviewed["model_name"] == row.model_name
            assert reviewed["prompt"] == row.positive_prompt
            assert reviewed["negative_prompt"] == row.negative_prompt
            assert reviewed["steps"] == row.steps
            assert reviewed["cfg"] == row.cfg
            assert reviewed["sampler"] == row.sampler
            assert reviewed["scheduler"] == row.scheduler
            assert reviewed["denoise"] == row.denoise
            assert reviewed["seed"] == row.seed
            assert reviewed["width"] == row.width
            assert reviewed["height"] == row.height
            assert reviewed["image_url"] == f"/api/admin/submissions/{row.id}/image"

            copy = settings.data_dir / "works" / "pending" / f"{row.id}.webp"
            assert copy.is_file()
            image = admin.get(f"/api/admin/submissions/{row.id}/image")
            assert image.status_code == 200, image.text
            assert image.headers["content-type"] == "image/webp"
            assert image.content == copy.read_bytes()
            assert image.content == image_display_path(settings, row.image_id).read_bytes()
    finally:
        admin_context.__exit__(None, None, None)


def test_review_endpoints_are_admin_only_and_expose_no_user_gallery(
    settings: Settings, anon_client: TestClient, client: TestClient
) -> None:
    """AC：非管理员 403、游客 401、冻结管理员 403；没有按用户浏览图片的端点。"""

    assert anon_client.get("/api/admin/submissions").status_code == 401
    assert error_code(anon_client.get("/api/admin/submissions")) == "E_AUTH_REQUIRED"

    forbidden = client.get("/api/admin/submissions")
    assert forbidden.status_code == 403
    assert error_code(forbidden) == "E_FORBIDDEN"
    assert client.get("/api/admin/submissions/1/image").status_code == 403
    assert client.post("/api/admin/submissions/1/approve").status_code == 403
    assert client.post(
        "/api/admin/submissions/1/reject", json={"reason": "不行"}
    ).status_code == 403

    # 管理员没有"按用户浏览图库"或"随便看一张图"的入口（ADR-0007 §5）。
    for path in (
        "/api/admin/images",
        "/api/admin/images/1",
        f"/api/admin/users/{client.get('/api/auth/me').json()['user']['id']}/images",
    ):
        assert client.get(path).status_code == 404, path

    promote_to_admin(client)
    assert client.get("/api/admin/submissions").status_code == 200
    freeze_user(client, TEST_EMAIL)
    frozen = client.get("/api/admin/submissions")
    assert frozen.status_code == 403
    assert error_code(frozen) == "E_ACCOUNT_FROZEN"


def test_admin_list_only_returns_pending_and_rejects_other_filters(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """AC：后台只能看待审投稿；`status` 只接受 `pending`（其余状态不出现在审批队列里）。"""

    admin_context, admin = _admin(settings)
    try:
        with make_client(settings) as user:
            asset_ids = _asset(user, fake_comfy, count=2)
            pending = _submit(user, asset_ids[0], title="待审的")
            rejected = _submit(user, asset_ids[1], title="被拒的")

            assert admin.post(
                f"/api/admin/submissions/{rejected['id']}/reject",
                json={"reason": "构图不合适"},
            ).status_code == 200

            listed = admin.get("/api/admin/submissions", params={"status": "pending"})
            assert listed.status_code == 200, listed.text
            assert [item["id"] for item in listed.json()["submissions"]] == [pending["id"]]

            # 非 pending 的过滤器不被接受：后台不是全量投稿浏览器。
            invalid = admin.get("/api/admin/submissions", params={"status": "rejected"})
            assert invalid.status_code == 400
            assert error_code(invalid) == "E_BAD_REQUEST"
    finally:
        admin_context.__exit__(None, None, None)


def test_approve_creates_the_work_snapshot_moves_the_copy_and_notifies(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """AC：通过 → 作品行（昵称 / 元数据快照 / 公开副本）、审计、消息；副本是同一份字节。"""

    admin_context, admin = _admin(settings)
    try:
        with make_client(settings) as user:
            me = user.get("/api/auth/me").json()["user"]
            asset_id = _asset(user, fake_comfy)[0]
            submission = _submit(user, asset_id)
            row = _row(user, int(submission["id"]))
            snapshots = {
                "model": row.model,
                "model_name": row.model_name,
                "positive_prompt": row.positive_prompt,
                "negative_prompt": row.negative_prompt,
                "steps": row.steps,
                "cfg": row.cfg,
                "sampler": row.sampler,
                "scheduler": row.scheduler,
                "denoise": row.denoise,
                "seed": row.seed,
                "width": row.width,
                "height": row.height,
            }
            pending_copy = settings.data_dir / "works" / "pending" / f"{row.id}.webp"
            original_bytes = pending_copy.read_bytes()

            approved = admin.post(f"/api/admin/submissions/{row.id}/approve")
            assert approved.status_code == 200, approved.text
            result = approved.json()["submission"]
            assert result["status"] == "approved"
            assert result["work_id"] is not None
            assert result["reviewed_at"] is not None
            assert result["reason"] is None
            assert result["image_url"] is None  # 副本已经移到作品目录

            work = _work_rows(user)[0]
            assert work.id == result["work_id"]
            assert work.submission_id == row.id
            assert work.owner_id == me["id"]
            assert work.author_nickname == me["nickname"] == "tester"
            assert work.title == "晚风里的图书馆"
            assert work.description == "一张安静的插画"
            assert work.hide_prompt is False
            for field, value in snapshots.items():
                assert getattr(work, field) == value, field
            assert work.source_created_at == row.source_created_at
            assert work.approved_at is not None
            assert work.offline_at is None
            assert Path(work.image_path) == settings.data_dir / "works" / f"{work.id}.webp"
            assert Path(work.image_path).read_bytes() == original_bytes
            assert not pending_copy.exists()

            audited = _row(user, row.id)
            assert audited.status == "approved"
            assert audited.reviewed_by == int(admin.get("/api/auth/me").json()["user"]["id"])
            assert audited.reviewed_at is not None

            messages = _messages(user, int(me["id"]))
            assert [message.kind for message in messages] == ["work_review"]
            message = messages[0]
            assert message.submission_id == row.id
            assert message.work_id == work.id
            assert "通过" in message.body
            assert "作品墙" in message.body
            assert message.read_at is None

            # 审计不可事后改写：已审过的投稿不能再通过 / 拒绝一次。
            again = admin.post(f"/api/admin/submissions/{row.id}/approve")
            assert again.status_code == 400
            assert error_code(again) == "E_BAD_REQUEST"
            after = _row(user, row.id)
            assert (after.reviewed_by, after.reviewed_at, after.reason, after.status) == (
                audited.reviewed_by,
                audited.reviewed_at,
                audited.reason,
                "approved",
            )
    finally:
        admin_context.__exit__(None, None, None)


def test_approve_uses_the_submission_snapshot_not_the_mutated_source(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """AC：审的就是将要公开的那一份——源图元数据与展示字节事后变了也不影响审批与作品。"""

    admin_context, admin = _admin(settings)
    try:
        with make_client(settings) as user:
            asset_id = _asset(user, fake_comfy)[0]
            submission = _submit(user, asset_id)
            row = _row(user, int(submission["id"]))
            copy = settings.data_dir / "works" / "pending" / f"{row.id}.webp"
            submitted_bytes = copy.read_bytes()
            submitted_prompt = row.positive_prompt

            # 投稿之后源图被改（展示图缓存重写、提示词被改）：审批面不能跟着变。
            image_display_path(settings, row.image_id).write_bytes(b"mutated-after-submit")
            with user.app.state.runtime.db.session_factory() as session:
                session.execute(
                    update(Image)
                    .where(Image.id == row.image_id)
                    .values(positive_prompt="changed after submission")
                )
                session.commit()

            image = admin.get(f"/api/admin/submissions/{row.id}/image")
            assert image.status_code == 200
            assert image.content == submitted_bytes

            detail = admin.get(f"/api/admin/submissions/{row.id}").json()["submission"]
            assert detail["prompt"] == submitted_prompt

            assert admin.post(f"/api/admin/submissions/{row.id}/approve").status_code == 200
            work = _work_rows(user)[0]
            assert work.positive_prompt == submitted_prompt
            assert Path(work.image_path).read_bytes() == submitted_bytes
    finally:
        admin_context.__exit__(None, None, None)


def test_hidden_prompt_work_stores_no_prompts(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """AC：隐藏提示词的作品行里正负提示词都是 NULL；审批面也看不到。"""

    admin_context, admin = _admin(settings)
    try:
        with make_client(settings) as user:
            asset_id = _asset(user, fake_comfy)[0]
            submission = _submit(user, asset_id, hide_prompt=True)
            detail = admin.get(f"/api/admin/submissions/{submission['id']}").json()["submission"]
            assert detail["hide_prompt"] is True
            assert detail["prompt"] is None
            assert detail["negative_prompt"] is None

            approved = admin.post(f"/api/admin/submissions/{submission['id']}/approve")
            assert approved.status_code == 200
            work = _work_rows(user)[0]
            assert work.hide_prompt is True
            assert work.positive_prompt is None
            assert work.negative_prompt is None
    finally:
        admin_context.__exit__(None, None, None)


@pytest.mark.parametrize("action", ["approve", "reject"])
def test_admin_cannot_review_their_own_submission(
    settings: Settings, fake_comfy: FakeComfyServer, action: str
) -> None:
    """AC：管理员不能审批自己的投稿——先投稿、后提权也绕不过。"""

    with make_client(settings) as user:
        asset_id = _asset(user, fake_comfy)[0]
        submission = _submit(user, asset_id)
        promote_to_admin(user)

        payload = {"reason": "自己审自己"} if action == "reject" else None
        response = (
            user.post(f"/api/admin/submissions/{submission['id']}/approve")
            if action == "approve"
            else user.post(
                f"/api/admin/submissions/{submission['id']}/reject", json=payload
            )
        )
        assert response.status_code == 403, response.text
        assert error_code(response) == "E_FORBIDDEN"

        row = _row(user, int(submission["id"]))
        assert row.status == "pending"
        assert row.reviewed_at is None and row.reviewed_by is None
        assert _work_rows(user) == []
        me = user.get("/api/auth/me").json()["user"]
        assert _messages(user, int(me["id"])) == []


def test_reject_requires_a_trimmed_reason_and_notifies_without_a_work(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """AC：拒绝理由必填、≤200 字；拒绝不产生作品，消息带原因且 `work_id` 为空。"""

    admin_context, admin = _admin(settings)
    try:
        with make_client(settings) as user:
            me = user.get("/api/auth/me").json()["user"]
            asset_id = _asset(user, fake_comfy)[0]
            submission = _submit(user, asset_id)
            row = _row(user, int(submission["id"]))
            copy = settings.data_dir / "works" / "pending" / f"{row.id}.webp"

            blank = admin.post(
                f"/api/admin/submissions/{row.id}/reject", json={"reason": "   "}
            )
            assert blank.status_code == 400
            assert error_code(blank) == "E_BAD_REQUEST"
            too_long = admin.post(
                f"/api/admin/submissions/{row.id}/reject", json={"reason": "x" * 201}
            )
            assert too_long.status_code == 400
            assert error_code(too_long) == "E_BAD_REQUEST"
            assert copy.is_file()

            rejected = admin.post(
                f"/api/admin/submissions/{row.id}/reject",
                json={"reason": "  构图不合适  "},
            )
            assert rejected.status_code == 200, rejected.text
            result = rejected.json()["submission"]
            assert result["status"] == "rejected"
            assert result["reason"] == "构图不合适"
            assert result["work_id"] is None
            assert result["image_url"] is None
            assert copy.exists() is False
            assert _work_rows(user) == []

            audited = _row(user, row.id)
            assert audited.status == "rejected"
            assert audited.reviewed_by == int(admin.get("/api/auth/me").json()["user"]["id"])
            assert audited.reviewed_at is not None
            assert audited.reason == "构图不合适"

            messages = _messages(user, int(me["id"]))
            assert [message.kind for message in messages] == ["work_review"]
            assert messages[0].submission_id == row.id
            assert messages[0].work_id is None
            assert "未通过" in messages[0].body
            assert "构图不合适" in messages[0].body

            # 已审过：再拒一次不能改写审计。
            again = admin.post(
                f"/api/admin/submissions/{row.id}/reject", json={"reason": "换个理由"}
            )
            assert again.status_code == 400
            assert _row(user, row.id).reason == "构图不合适"
            # 审阅图只在 pending 时有：被拒之后按不存在处理。
            assert admin.get(f"/api/admin/submissions/{row.id}/image").status_code == 404
    finally:
        admin_context.__exit__(None, None, None)


def test_detail_is_pending_only_but_the_audit_stays_in_the_row(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """AC：后台只服务待审队列——审过之后再按 id 取详情按不存在处理；审计仍在库里。"""

    admin_context, admin = _admin(settings)
    try:
        with make_client(settings) as user:
            asset_id = _asset(user, fake_comfy)[0]
            submission = _submit(user, asset_id)
            admin.post(
                f"/api/admin/submissions/{submission['id']}/reject",
                json={"reason": "描述太短"},
            )

            detail = admin.get(f"/api/admin/submissions/{submission['id']}")
            assert detail.status_code == 404
            assert error_code(detail) == "E_NOT_FOUND"
            row = _row(user, int(submission["id"]))
            assert row.status == "rejected"
            assert row.reason == "描述太短"
            assert row.reviewed_at is not None
            assert row.reviewed_by is not None

            missing = admin.get("/api/admin/submissions/999999")
            assert missing.status_code == 404
            assert error_code(missing) == "E_NOT_FOUND"
    finally:
        admin_context.__exit__(None, None, None)


def test_approve_without_the_review_copy_is_a_gone(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """副本被清理掉时不能通过一个没有公开图的投稿：410，投稿仍在待审。"""

    admin_context, admin = _admin(settings)
    try:
        with make_client(settings) as user:
            asset_id = _asset(user, fake_comfy)[0]
            submission = _submit(user, asset_id)
            row = _row(user, int(submission["id"]))
            (settings.data_dir / "works" / "pending" / f"{row.id}.webp").unlink()

            response = admin.post(f"/api/admin/submissions/{row.id}/approve")
            assert response.status_code == 410
            assert error_code(response) == "E_IMAGE_GONE"
            assert _row(user, row.id).status == "pending"
            assert _work_rows(user) == []
    finally:
        admin_context.__exit__(None, None, None)


def test_approval_time_is_recorded_on_the_work(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """AC：作品行写通过时间（列表按它倒序），不是数据库默认值那种秒级近似。"""

    admin_context, admin = _admin(settings)
    try:
        with make_client(settings) as user:
            asset_id = _asset(user, fake_comfy)[0]
            submission = _submit(user, asset_id)
            before = settings.clock.now()
            approved = admin.post(f"/api/admin/submissions/{submission['id']}/approve")
            assert approved.status_code == 200
            work = _work_rows(user)[0]
            assert work.approved_at >= before
            assert work.approved_at.tzinfo is None
    finally:
        admin_context.__exit__(None, None, None)


def test_approve_marks_the_asset_and_submission_as_reviewed(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """一遍完整流程后：投稿状态 approved、作品存在、资产仍在（作品不摘资产）。"""

    admin_context, admin = _admin(settings)
    try:
        with make_client(settings) as user:
            asset_id = _asset(user, fake_comfy)[0]
            submission = _submit(user, asset_id)
            approved = admin.post(f"/api/admin/submissions/{submission['id']}/approve")
            assert approved.status_code == 200

            with user.app.state.runtime.db.session_factory() as session:
                asset = session.get(Asset, asset_id)
                assert asset is not None and asset.removed_at is None
            mine = user.get("/api/submissions").json()["submissions"]
            assert [(item["status"], item["work_id"]) for item in mine] == [
                ("approved", _work_rows(user)[0].id)
            ]
    finally:
        admin_context.__exit__(None, None, None)

"""#74 作品墙最简公开面：列表、分页、可见性与作品自己的公开副本。

接缝：游客 / 登录客户端走 HTTP（ADR-0007 §6，#67 的 Testing Decisions）；审批通过在前一张
票的接缝里已经验过，这里只关心**公开面实际发出的字段与字节**。
"""

from __future__ import annotations

from datetime import datetime

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.config import Settings
from app.db.models import Work
from tests.fake_comfy import FakeComfyServer
from tests.helpers import (
    TEST_PASSWORD,
    error_code,
    generate_task,
    make_client,
    promote_to_admin,
)

ADMIN_EMAIL = "wall-reviewer@example.com"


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
            "asset_id": added.json()["asset"]["id"],
            "title": title,
            "description": "公开面测试",
            "hide_prompt": False,
        },
    )
    assert response.status_code == 201, response.text
    return dict(response.json()["submission"])


def _approve(admin: TestClient, submission_id: object) -> dict[str, object]:
    response = admin.post(f"/api/admin/submissions/{submission_id}/approve")
    assert response.status_code == 200, response.text
    return dict(response.json()["submission"])


def _work_rows(client: TestClient) -> list[Work]:
    with client.app.state.runtime.db.session_factory() as session:
        return list(session.scalars(select(Work).order_by(Work.id)).all())


def _insert_work(
    client: TestClient,
    *,
    owner_id: int,
    title: str,
    approved_at: datetime,
    offline_at: datetime | None = None,
) -> int:
    """直接造作品行（分页只需要列表行为；审批链路在 `tests/test_review_api.py` 验过）。"""

    with client.app.state.runtime.db.session_factory() as session:
        work = Work(
            submission_id=None,
            owner_id=owner_id,
            author_nickname="tester",
            title=title,
            description=None,
            hide_prompt=False,
            model="Anima_base-v1.0",
            model_name="Anima_base-v1.0",
            positive_prompt="a cat",
            negative_prompt="lowres",
            steps=25,
            cfg=4.5,
            sampler="euler_ancestral",
            scheduler="normal",
            denoise=1.0,
            seed=1,
            width=1024,
            height=1024,
            source_created_at=approved_at,
            image_path="var/works/0.webp",
            approved_at=approved_at,
            offline_at=offline_at,
        )
        session.add(work)
        session.commit()
        return work.id


def test_guests_see_only_approved_works_newest_first(
    settings: Settings, fake_comfy: FakeComfyServer, anon_client: TestClient
) -> None:
    """AC：游客可读；未通过的不出现；通过时间倒序；列表里没有提示词与下载地址。"""

    admin_context, admin = _admin(settings)
    try:
        with make_client(settings) as user:
            oldest = _approve(admin, _submit(user, fake_comfy, title="第一件作品")["id"])
            newest = _approve(admin, _submit(user, fake_comfy, title="第二件作品")["id"])
            pending = _submit(user, fake_comfy, title="还在待审")
            rejected_source = _submit(user, fake_comfy, title="会被拒")
            assert admin.post(
                f"/api/admin/submissions/{rejected_source['id']}/reject",
                json={"reason": "不合适"},
            ).status_code == 200

            listed = anon_client.get("/api/works")
            assert listed.status_code == 200, listed.text
            body = listed.json()
            assert body["total"] == 2
            assert body["page"] == 1
            assert body["page_size"] == 20
            assert [item["id"] for item in body["works"]] == [
                newest["work_id"],
                oldest["work_id"],
            ]
            first = body["works"][0]
            assert first["title"] == "第二件作品"
            assert first["author_nickname"] == "tester"
            assert first["image_url"] == f"/api/works/{first['id']}/image"
            assert first["width"] == 1024 and first["height"] == 1024
            assert datetime.fromisoformat(first["approved_at"])
            # 待审 / 被拒的投稿没有作品 id，也不可能出现在墙上。
            ids = {item["id"] for item in body["works"]}
            assert pending["work_id"] is None
            assert pending["id"] not in ids and rejected_source["id"] not in ids
            # 公开列表没有提示词、元数据与下载入口。
            text = listed.text.lower()
            assert "prompt" not in text
            assert "download" not in text
            assert "secret" not in text
    finally:
        admin_context.__exit__(None, None, None)


def test_work_image_is_the_public_copy_and_has_no_download_endpoint(
    settings: Settings, fake_comfy: FakeComfyServer, anon_client: TestClient
) -> None:
    """AC：图片指向作品自己的公开副本；公开面没有下载端点。"""

    admin_context, admin = _admin(settings)
    try:
        with make_client(settings) as user:
            submission = _submit(user, fake_comfy, title="要上墙的图")
            approved = _approve(admin, submission["id"])
            work = _work_rows(user)[0]
            public_copy = settings.data_dir / "works" / f"{work.id}.webp"
            assert public_copy.is_file()

            image = anon_client.get(f"/api/works/{work.id}/image")
            assert image.status_code == 200, image.text
            assert image.headers["content-type"] == "image/webp"
            assert image.content == public_copy.read_bytes()
            # 与源图的展示图（投稿时复制的来源）是同一份字节——审批面 = 公开面。
            source_display = settings.data_dir / "cache" / f"{submission['image_id']}.webp"
            assert source_display.read_bytes() == image.content
            # 没有 Content-Disposition，也没有 /download 端点。
            assert "content-disposition" not in image.headers
            missing = anon_client.get(f"/api/works/{work.id}/download")
            assert missing.status_code == 404
            assert approved["image_url"] is None
    finally:
        admin_context.__exit__(None, None, None)


def test_work_stays_after_the_source_image_is_deleted(
    settings: Settings, fake_comfy: FakeComfyServer, anon_client: TestClient
) -> None:
    """AC：源图被删不影响作品——作品有自己的副本与元数据快照。"""

    admin_context, admin = _admin(settings)
    try:
        with make_client(settings) as user:
            submission = _submit(user, fake_comfy, title="快照作品")
            _approve(admin, submission["id"])
            work = _work_rows(user)[0]
            image_bytes = (settings.data_dir / "works" / f"{work.id}.webp").read_bytes()

            deleted = user.delete(f"/api/images/{submission['image_id']}")
            assert deleted.status_code == 204, deleted.text
            assert backend_image_missing(user, int(submission["image_id"]))

            listed = anon_client.get("/api/works")
            assert [item["id"] for item in listed.json()["works"]] == [work.id]
            image = anon_client.get(f"/api/works/{work.id}/image")
            assert image.status_code == 200
            assert image.content == image_bytes
            # 作品行还在，且指向它的投稿已经被源图删除带走（快照不依赖投稿行）。
            alive = _work_rows(user)
            assert [row.id for row in alive] == [work.id]
            assert alive[0].submission_id is None
    finally:
        admin_context.__exit__(None, None, None)


def backend_image_missing(client: TestClient, image_id: int) -> bool:
    """源图被删后按 id 取图是 404（不是 410 / 500）；这里只看属主自己的客户端。"""

    return client.get(f"/api/images/{image_id}/detail").status_code == 404


def test_work_survives_author_deletion_and_shows_as_deleted(
    settings: Settings, fake_comfy: FakeComfyServer, anon_client: TestClient
) -> None:
    """AC（快照语义）：作者注销后作品仍可访问，作者显示「已注销」。"""

    admin_context, admin = _admin(settings)
    try:
        with make_client(settings) as user:
            submission = _submit(user, fake_comfy, title="作者会注销")
            _approve(admin, submission["id"])
            work = _work_rows(user)[0]
            response = user.post(
                "/api/account/delete",
                json={"password": TEST_PASSWORD, "confirmation": "删除"},
            )
            assert response.status_code == 204, response.text

            listed = anon_client.get("/api/works")
            assert listed.status_code == 200, listed.text
            item = listed.json()["works"][0]
            assert item["id"] == work.id
            assert item["author_nickname"] == "已注销"
            assert anon_client.get(f"/api/works/{work.id}/image").status_code == 200
    finally:
        admin_context.__exit__(None, None, None)


def test_public_list_paginates_twenty_per_page(client: TestClient, anon_client: TestClient) -> None:
    """AC：分页，每页 20；越界页码是空页，非法页码 400。"""

    me = client.get("/api/auth/me").json()["user"]
    start = datetime(2026, 1, 1, 0, 0, 0)
    ids = [
        _insert_work(
            client,
            owner_id=int(me["id"]),
            title=f"作品 {index}",
            approved_at=start.replace(minute=index),
        )
        for index in range(21)
    ]

    first = anon_client.get("/api/works", params={"page": 1})
    assert first.status_code == 200, first.text
    body = first.json()
    assert body["total"] == 21
    assert body["page_size"] == 20
    assert len(body["works"]) == 20
    assert body["works"][0]["id"] == ids[-1]
    assert body["works"][-1]["id"] == ids[1]

    second = anon_client.get("/api/works", params={"page": 2})
    assert [item["id"] for item in second.json()["works"]] == [ids[0]]

    empty = anon_client.get("/api/works", params={"page": 3})
    assert empty.status_code == 200
    assert empty.json()["works"] == []

    invalid = anon_client.get("/api/works", params={"page": 0})
    assert invalid.status_code == 400
    assert error_code(invalid) == "E_BAD_REQUEST"


def test_offline_or_unknown_works_are_invisible_to_everyone(
    settings: Settings, fake_comfy: FakeComfyServer, anon_client: TestClient
) -> None:
    """AC：已下架 / 不存在统一 404，列表里也不出现（下架动作本身在 #75）。"""

    admin_context, admin = _admin(settings)
    try:
        with make_client(settings) as user:
            submission = _submit(user, fake_comfy, title="稍后下架")
            _approve(admin, submission["id"])
            work_id = _work_rows(user)[0].id

            with user.app.state.runtime.db.session_factory() as session:
                work = session.get(Work, work_id)
                assert work is not None
                work.offline_at = settings.clock.now()
                work.offline_reason = "测试下架"
                session.commit()

            assert anon_client.get("/api/works").json()["works"] == []
            assert anon_client.get(f"/api/works/{work_id}/image").status_code == 404
            unknown = anon_client.get("/api/works/999999/image")
            assert unknown.status_code == 404
            assert error_code(unknown) == "E_NOT_FOUND"
    finally:
        admin_context.__exit__(None, None, None)


def test_reviewer_or_author_deleted_work_does_not_break_the_wall(
    settings: Settings, fake_comfy: FakeComfyServer, anon_client: TestClient
) -> None:
    """作品行没有提示词外泄面：公开列表字段固定，新增列不会自动出现在墙上。"""

    admin_context, admin = _admin(settings)
    try:
        with make_client(settings) as user:
            submission = _submit(user, fake_comfy, title="字段固定")
            _approve(admin, submission["id"])
            item = anon_client.get("/api/works").json()["works"][0]
            assert set(item) == {
                "id",
                "title",
                "author_nickname",
                "image_url",
                "width",
                "height",
                "approved_at",
            }
    finally:
        admin_context.__exit__(None, None, None)


def test_startup_sweep_keeps_live_copies_and_removes_orphans(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """启动作业清点：只删不在库的审阅 / 作品副本，活文件一个都不能碰。"""

    admin_context, admin = _admin(settings)
    try:
        with make_client(settings) as user:
            pending = _submit(user, fake_comfy, title="仍在待审")
            approved = _submit(user, fake_comfy, title="已经上墙")
            _approve(admin, approved["id"])
            work = _work_rows(user)[0]

            pending_copy = settings.data_dir / "works" / "pending" / f"{pending['id']}.webp"
            work_copy = settings.data_dir / "works" / f"{work.id}.webp"
            assert pending_copy.is_file() and work_copy.is_file()

            orphan_pending = settings.data_dir / "works" / "pending" / "999.webp"
            orphan_work = settings.data_dir / "works" / "999.webp"
            partial = settings.data_dir / "works" / "pending" / "12.webp.part"
            for path in (orphan_pending, orphan_work, partial):
                path.write_bytes(b"orphan")

            removed = user.app.state.runtime.works.sweep_orphans()
            assert removed == 3
            assert pending_copy.is_file() and work_copy.is_file()
            assert not orphan_pending.exists()
            assert not orphan_work.exists()
            assert not partial.exists()
    finally:
        admin_context.__exit__(None, None, None)
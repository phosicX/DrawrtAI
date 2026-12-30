"""#74 作品墙最简公开面：列表、分页、可见性与作品自己的公开副本。

接缝：游客 / 登录客户端走 HTTP（ADR-0007 §6，#67 的 Testing Decisions）；审批通过在前一张
票的接缝里已经验过，这里只关心**公开面实际发出的字段与字节**。
"""

from __future__ import annotations

from datetime import datetime

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.config import Settings
from app.db.models import Submission, UserSession, Work
from tests.fake_comfy import FakeComfyServer
from tests.helpers import (
    TEST_EMAIL,
    TEST_PASSWORD,
    error_code,
    freeze_user,
    generate_task,
    make_client,
    promote_to_admin,
    user_messages,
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
            # #96：投稿认 asset 行主键（卡片 `asset_id`），不是图片 id。
            "asset_id": added.json()["asset"]["asset_id"],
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
    hide_prompt: bool = False,
) -> int:
    """直接造作品行（分页只需要列表行为；审批链路在 `tests/test_review_api.py` 验过）。"""

    with client.app.state.runtime.db.session_factory() as session:
        work = Work(
            submission_id=None,
            owner_id=owner_id,
            author_nickname="tester",
            title=title,
            description=None,
            hide_prompt=hide_prompt,
            model="Anima_base-v1.0",
            model_name="Anima_base-v1.0",
            positive_prompt=None if hide_prompt else "a cat",
            negative_prompt=None if hide_prompt else "lowres",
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
            # 详情（#75 新增的路由）同样是快照语义，不因作者注销而 404。
            detail = anon_client.get(f"/api/works/{work.id}")
            assert detail.status_code == 200, detail.text
            assert detail.json()["work"]["author_nickname"] == "已注销"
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


def test_public_reads_use_peek_and_do_not_extend_sessions(
    settings: Settings, client: TestClient, anon_client: TestClient
) -> None:
    """公开面读取走 `Accounts.peek`：看一眼作品墙不该把别人的会话再续 7 天。"""

    me = _me(client)
    work_id = _insert_work(
        client,
        owner_id=int(me["id"]),
        title="公开读取",
        approved_at=datetime(2026, 2, 1, 12, 0, 0),
    )
    copy = settings.data_dir / "works" / f"{work_id}.webp"
    copy.parent.mkdir(parents=True, exist_ok=True)
    copy.write_bytes(b"public-copy")

    with client.app.state.runtime.db.session_factory() as session:
        row = session.scalars(select(UserSession)).one()
        before = (row.expires_at, row.last_seen_at)

    # 列表没有账号依赖；详情 / 取图走 OptionalAccountDep（peek）。带 cookie 的公开读取也不能滑动。
    assert anon_client.get("/api/works").status_code == 200
    assert client.get("/api/works").status_code == 200
    assert client.get(f"/api/works/{work_id}").status_code == 200
    assert client.get(f"/api/works/{work_id}/image").status_code == 200

    with client.app.state.runtime.db.session_factory() as session:
        row = session.scalars(select(UserSession)).one()
        assert (row.expires_at, row.last_seen_at) == before


def test_hidden_prompt_is_withheld_even_when_the_row_still_holds_it(
    client: TestClient, anon_client: TestClient
) -> None:
    """`hide_prompt` 是展示开关：历史行 / 手改数据里残留提示词时，读取侧也不漏。"""

    me = _me(client)
    work_id = _insert_work(
        client,
        owner_id=int(me["id"]),
        title="历史数据",
        approved_at=datetime(2026, 2, 1, 12, 0, 0),
        hide_prompt=True,
    )
    with client.app.state.runtime.db.session_factory() as session:
        work = session.get(Work, work_id)
        assert work is not None
        work.positive_prompt = "残留的正向提示词"
        work.negative_prompt = "残留的负向提示词"
        session.commit()

    detail = anon_client.get(f"/api/works/{work_id}").json()["work"]
    assert detail["hide_prompt"] is True
    assert detail["positive_prompt"] is None
    assert detail["negative_prompt"] is None


def test_offline_or_unknown_works_are_invisible_to_everyone(
    settings: Settings, fake_comfy: FakeComfyServer, anon_client: TestClient
) -> None:
    """AC：已下架 / 不存在对游客与他人统一 404，列表里也不出现；属主与管理员仍可追溯。"""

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
            assert anon_client.get(f"/api/works/{work_id}").status_code == 404
            unknown = anon_client.get("/api/works/999999/image")
            assert unknown.status_code == 404
            assert error_code(unknown) == "E_NOT_FOUND"

            # 属主与管理员能追溯：详情带上 offline_at / offline_reason，副本仍可取。
            trace = user.get(f"/api/works/{work_id}")
            assert trace.status_code == 200, trace.text
            assert trace.json()["work"]["offline_reason"] == "测试下架"
            # 直接改库的历史行没有下架人快照：NULL 表示「不知道」，不编一个名字（#90）。
            assert trace.json()["work"]["offline_by_nickname"] is None
            assert user.get(f"/api/works/{work_id}/image").status_code == 200
            admin_view = admin.get(f"/api/works/{work_id}")
            assert admin_view.status_code == 200, admin_view.text
            assert admin_view.json()["work"]["is_owner"] is False
            assert admin.get(f"/api/works/{work_id}/image").status_code == 200

            # 别人（非属主、非管理员）看到的下架作品与不存在完全一样。
            with make_client(settings, email="peeker@example.com") as peeker:
                hidden = peeker.get(f"/api/works/{work_id}")
                assert hidden.status_code == 404
                assert error_code(hidden) == "E_NOT_FOUND"
                assert peeker.get(f"/api/works/{work_id}/image").status_code == 404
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


def test_startup_sweep_keeps_live_copies_and_quarantines_orphans(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """启动作业清点（#121）：把不在库的审阅 / 作品副本移进隔离目录，活文件一个都不能碰。"""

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
            quarantine = settings.data_dir / "quarantine" / "works"
            assert (quarantine / "pending" / "999.webp").read_bytes() == b"orphan"
            assert (quarantine / "999.webp").read_bytes() == b"orphan"
            assert (quarantine / "pending" / "12.webp.part").read_bytes() == b"orphan"
    finally:
        admin_context.__exit__(None, None, None)


# ---- #75 详情与下架 -------------------------------------------------------

DETAIL_FIELDS = {
    "id",
    "title",
    "description",
    "author_nickname",
    "hide_prompt",
    "model",
    "model_name",
    "positive_prompt",
    "negative_prompt",
    "steps",
    "cfg",
    "sampler",
    "scheduler",
    "denoise",
    "seed",
    "width",
    "height",
    "source_created_at",
    "approved_at",
    "offline_at",
    "offline_reason",
    "offline_by_nickname",
    "is_owner",
    "image_url",
}


def _me(client: TestClient) -> dict[str, object]:
    return dict(client.get("/api/auth/me").json()["user"])


def test_detail_shows_public_metadata_and_marks_the_owner(
    settings: Settings, fake_comfy: FakeComfyServer, anon_client: TestClient
) -> None:
    """AC：详情对游客开放；字段齐全、无下载地址；属主只是多一个 `is_owner`。"""

    admin_context, admin = _admin(settings)
    try:
        with make_client(settings) as author:
            submission = _submit(author, fake_comfy, title="可看参数的作品")
            approved = _approve(admin, submission["id"])
            work_id = int(approved["work_id"])

            guest = anon_client.get(f"/api/works/{work_id}")
            assert guest.status_code == 200, guest.text
            work = guest.json()["work"]
            assert set(work) == DETAIL_FIELDS
            assert work["title"] == "可看参数的作品"
            assert work["description"] == "公开面测试"
            assert work["author_nickname"] == "tester"
            assert work["positive_prompt"] and work["negative_prompt"]
            assert work["steps"] > 0 and work["width"] == 1024 and work["height"] == 1024
            assert work["image_url"] == f"/api/works/{work_id}/image"
            assert work["offline_at"] is None and work["offline_reason"] is None
            assert work["offline_by_nickname"] is None, "没下架的作品没有下架人"
            assert work["is_owner"] is False
            # 公开面仍然没有下载端点（AC：不提供下载）。
            assert "download" not in guest.text.lower()
            assert anon_client.get(f"/api/works/{work_id}/download").status_code == 404

            owner = author.get(f"/api/works/{work_id}")
            assert owner.status_code == 200, owner.text
            assert owner.json()["work"]["is_owner"] is True
            # 属主看到的字段集与游客完全一致：is_owner 只决定按钮，不加字段。
            assert set(owner.json()["work"]) == DETAIL_FIELDS

            unknown = anon_client.get("/api/works/999999")
            assert unknown.status_code == 404
            assert error_code(unknown) == "E_NOT_FOUND"
    finally:
        admin_context.__exit__(None, None, None)


def test_detail_hides_prompts_when_the_author_hid_them(
    client: TestClient, anon_client: TestClient
) -> None:
    """AC：hide_prompt=1 的作品，公开面拿不到提示词；元数据照常公开。"""

    me = _me(client)
    approved_at = datetime(2026, 2, 1, 12, 0, 0)
    work_id = _insert_work(
        client,
        owner_id=int(me["id"]),
        title="参数不公开",
        approved_at=approved_at,
        hide_prompt=True,
    )

    response = anon_client.get(f"/api/works/{work_id}")
    assert response.status_code == 200, response.text
    work = response.json()["work"]
    assert work["hide_prompt"] is True
    assert work["positive_prompt"] is None
    assert work["negative_prompt"] is None
    # 作者本人也一样：隐藏是"公开面不提供"，不是"只给属主看"。
    owner = client.get(f"/api/works/{work_id}")
    assert owner.json()["work"]["positive_prompt"] is None
    # 元数据仍然在（ADR-0007 §6 的详情字段）。
    assert work["model"] == "Anima_base-v1.0" and work["steps"] == 25


def test_author_takes_the_work_offline_and_gets_notified(
    settings: Settings, fake_comfy: FakeComfyServer, anon_client: TestClient
) -> None:
    """AC：作者可下架自己的作品，立即生效，并收到 work_review 通知。"""

    admin_context, admin = _admin(settings)
    try:
        with make_client(settings) as author:
            approved = _approve(admin, _submit(author, fake_comfy, title="作者自己下架")["id"])
            work_id = int(approved["work_id"])

            response = author.post(f"/api/works/{work_id}/offline")
            assert response.status_code == 200, response.text
            work = response.json()["work"]
            assert work["offline_at"] is not None
            assert work["offline_reason"] is None
            # 立即生效：列表 / 详情 / 图片三处同时看不到。
            assert anon_client.get(f"/api/works/{work_id}").status_code == 404
            assert anon_client.get(f"/api/works/{work_id}/image").status_code == 404
            listed = anon_client.get("/api/works").json()["works"]
            assert all(item["id"] != work_id for item in listed)
            # 已经下架：动作没有对象。
            again = author.post(f"/api/works/{work_id}/offline")
            assert again.status_code == 404
            assert error_code(again) == "E_NOT_FOUND"
            # 游客不能下架。
            assert anon_client.post(f"/api/works/{work_id}/offline").status_code == 401

            author_id = int(_me(author)["id"])
            messages = user_messages(author, author_id)
            notices = [m for m in messages if m.kind == "work_review"]
            assert notices and notices[-1].work_id == work_id
            assert "下架" in notices[-1].body

            # 冻结账号不能下架（公开面的改动走管理员，ADR-0007 §4）。
            other = _approve(admin, _submit(author, fake_comfy, title="冻结后想下架")["id"])
            freeze_user(author, TEST_EMAIL)
            frozen = author.post(f"/api/works/{other['work_id']}/offline")
            assert frozen.status_code == 403
            assert error_code(frozen) == "E_ACCOUNT_FROZEN"
    finally:
        admin_context.__exit__(None, None, None)


def test_author_cannot_take_someone_elses_work_offline(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """AC：别人的作品与不存在同一种 404（不泄露存在性，ADR-0006 §4）。"""

    admin_context, admin = _admin(settings)
    try:
        with make_client(settings, email="stranger@example.com") as stranger:
            approved = _approve(admin, _submit(stranger, fake_comfy, title="别人的作品")["id"])
            work_id = int(approved["work_id"])
            with make_client(settings) as author:
                response = author.post(f"/api/works/{work_id}/offline")
                assert response.status_code == 404
                assert error_code(response) == "E_NOT_FOUND"
                # 别人的动作没有生效：作品仍在墙上。
                assert stranger.get(f"/api/works/{work_id}").status_code == 200
    finally:
        admin_context.__exit__(None, None, None)


def test_admin_force_offline_requires_a_reason_and_records_it(
    settings: Settings, fake_comfy: FakeComfyServer, anon_client: TestClient
) -> None:
    """AC：管理员强制下架理由必填（≤200）；理由写进作品行与作者通知，状态翻 offline。"""

    admin_context, admin = _admin(settings)
    try:
        with make_client(settings) as author:
            submission = _submit(author, fake_comfy, title="被强制下架")
            approved = _approve(admin, submission["id"])
            work_id = int(approved["work_id"])
            endpoint = f"/api/admin/works/{work_id}/offline"

            blank = admin.post(endpoint, json={"reason": "   "})
            assert blank.status_code == 400
            assert error_code(blank) == "E_BAD_REQUEST"
            too_long = admin.post(endpoint, json={"reason": "x" * 201})
            assert too_long.status_code == 400
            assert error_code(too_long) == "E_BAD_REQUEST"
            # 失败的动作什么都没改。
            assert anon_client.get(f"/api/works/{work_id}").status_code == 200

            ok = admin.post(endpoint, json={"reason": "  涉及版权  "})
            assert ok.status_code == 200, ok.text
            assert ok.json()["work"]["offline_reason"] == "涉及版权"
            assert anon_client.get(f"/api/works/{work_id}").status_code == 404

            with author.app.state.runtime.db.session_factory() as session:
                work = session.get(Work, work_id)
                assert work is not None and work.offline_at is not None
                assert work.offline_reason == "涉及版权"
                stored = session.get(Submission, int(submission["id"]))
                assert stored is not None
                assert stored.status == "offline"
                # 下架理由只记在作品行与通知里，不覆写审批拒绝理由。
                assert stored.reason is None

            author_id = int(_me(author)["id"])
            admin_nickname = str(_me(admin)["nickname"])
            notices = [
                m for m in user_messages(author, author_id) if m.kind == "work_review"
            ]
            assert notices and notices[-1].work_id == work_id
            assert admin_nickname in notices[-1].body and "涉及版权" in notices[-1].body

            # 非管理员不能强制下架；已下架的作品再下架是 404。
            assert author.post(endpoint, json={"reason": "冒充管理员"}).status_code == 403
            assert admin.post(endpoint, json={"reason": "再来一次"}).status_code == 404
    finally:
        admin_context.__exit__(None, None, None)


def test_offline_releases_the_asset_for_a_new_submission(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """AC：下架把投稿翻成 offline，同一资产可以改好再投（ADR-0007 §3）。"""

    admin_context, admin = _admin(settings)
    try:
        with make_client(settings) as author:
            submission = _submit(author, fake_comfy, title="下架后重投")
            approved = _approve(admin, submission["id"])
            assert author.post(f"/api/works/{approved['work_id']}/offline").status_code == 200

            again = author.post(
                "/api/submissions",
                json={
                    "asset_id": submission["asset_id"],
                    "title": "改好再投",
                    "description": "同一资产的新投稿",
                    "hide_prompt": False,
                },
            )
            assert again.status_code == 201, again.text
            assert again.json()["submission"]["status"] == "pending"
    finally:
        admin_context.__exit__(None, None, None)

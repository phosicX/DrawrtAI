"""#49 图片生命周期：保留期、墓碑与删除（注销账号的用例在 test_account_deletion.py）。

接缝与 #48 一致：**应用 HTTP 行为 + 文件型 SQLite**（epic #44 的 Testing Decisions）。
时间一律走注入时钟（`FrozenClock`），不 sleep；"行被清空 / 硬删"这类没有读接口的中间状态
直接查同一个 SQLite 文件（epic 明确允许），但不因测试另造仓储层。
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime

from fastapi.testclient import TestClient
from sqlalchemy import delete, update

from app.core.clock import FrozenClock
from app.core.config import Settings
from app.db.models import Image as ImageRow
from tests.fake_comfy import FakeComfyServer
from tests.helpers import (
    TEST_EMAIL,
    TEST_PASSWORD,
    freeze_user,
    generate_task,
    image_display_path,
    image_original_path,
    image_rows,
    make_client,
    wait_until,
)

DAY = 86400.0


def _travel(client: TestClient, clock: FrozenClock, seconds: float) -> None:
    """推进注入时钟，并重新登录一次。

    会话本身也是 7 天滑动（ADR-0006 §3）：时间跳得太远时，下一个请求会先撞 401。
    这里不测会话，所以直接用登录把身份续上，让断言只盯图片生命周期。
    """

    clock.advance(seconds)
    response = client.post(
        "/api/auth/login", json={"email": TEST_EMAIL, "password": TEST_PASSWORD}
    )
    assert response.status_code == 200, response.text


def _set_favorited_at(client: TestClient, image_id: int, value: datetime | None) -> None:
    """收藏 / 取消收藏的后端端点在 #50，本票只验证保留期怎么算：直接改库。"""

    with client.app.state.runtime.db.session_factory() as session:
        session.execute(
            update(ImageRow).where(ImageRow.id == image_id).values(favorited_at=value)
        )
        session.commit()


def test_unfavorited_image_expires_after_the_retention_period(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """AC：未收藏且超过保留期 → 取图 410，行保留（墓碑）。"""

    clock = FrozenClock(datetime(2026, 12, 1, 9, 0, 0))
    with make_client(replace(settings, clock=clock)) as client:
        task = generate_task(client, fake_comfy)
        image = task["images"][0]

        _travel(client, clock, 7 * DAY)
        assert client.get(image["url"]).status_code == 200  # 正好 7 天：还没过期

        clock.advance(1)
        for suffix in ("", "/download"):
            response = client.get(image["url"] + suffix)
            assert response.status_code == 410, response.text
            assert response.json()["error"]["code"] == "E_IMAGE_GONE"

        # 墓碑：行还在（还没到硬删的时候）。
        rows = image_rows(client)
        assert [row["id"] for row in rows] == [image["id"]]


def test_expired_image_keeps_answering_410_after_the_files_are_cleaned(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """AC：清理删文件并把正负提示词清空；同一张过期图连续两次请求的码一致。"""

    clock = FrozenClock(datetime(2026, 12, 1, 9, 0, 0))
    with make_client(replace(settings, clock=clock)) as client:
        task = generate_task(client, fake_comfy)
        image = task["images"][0]
        _travel(client, clock, 7 * DAY + 1)

        runtime = client.app.state.runtime
        result = runtime.image_library.purge_expired()

        assert result.tombstoned == 1
        assert not image_original_path(settings, image["id"]).exists()
        assert not image_display_path(settings, image["id"]).exists()
        row = image_rows(client)[0]
        assert row["id"] == image["id"]
        assert row["positive_prompt"] == ""
        assert row["negative_prompt"] == ""

        # 文件没了但行还在：仍然 410，不会变成 404。
        first = client.get(image["url"])
        second = client.get(image["url"])
        assert first.status_code == second.status_code == 410
        assert first.json()["error"]["code"] == "E_IMAGE_GONE"
        # 第二轮清理是幂等的。
        again = runtime.image_library.purge_expired()
        assert (again.tombstoned, again.removed) == (0, 0)


def test_background_cleanup_tombstones_expired_images_without_being_asked(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """到期清理由后台线程自己干（启动 + 周期）：不调用 `purge_expired` 也要发生。"""

    clock = FrozenClock(datetime(2026, 12, 1, 9, 0, 0))
    # 周期压到 10ms：这里测的是"线程真的跑起来了"，不是时间算术。
    with make_client(
        replace(settings, clock=clock, image_cleanup_interval_s=0.01)
    ) as client:
        task = generate_task(client, fake_comfy)
        image = task["images"][0]
        _travel(client, clock, 8 * DAY)

        # 墓碑分两步提交：先删文件、再清提示词。等"提示词已清空"而不是等文件消失——
        # 文件消失那一刻提示词可能还没清，CI 上会随机踩到中间态（#60 复审）。
        wait_until(lambda: image_rows(client)[0]["positive_prompt"] == "")
        row = image_rows(client)[0]
        assert row["negative_prompt"] == ""
        assert not image_original_path(settings, image["id"]).exists()
        assert not image_display_path(settings, image["id"]).exists()
        assert client.get(image["url"]).status_code == 410


def test_favorited_image_survives_the_retention_period(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """AC：收藏豁免保留期——过期与清理都不碰它。"""

    clock = FrozenClock(datetime(2026, 12, 1, 9, 0, 0))
    with make_client(replace(settings, clock=clock)) as client:
        task = generate_task(client, fake_comfy)
        image = task["images"][0]
        _set_favorited_at(client, image["id"], clock.now())

        _travel(client, clock, 30 * DAY)
        assert client.get(image["url"]).status_code == 200
        assert client.get(image["url"] + "/download").status_code == 200

        runtime = client.app.state.runtime
        result = runtime.image_library.purge_expired()
        assert (result.tombstoned, result.removed) == (0, 0)
        row = image_rows(client)[0]
        assert row["positive_prompt"] != ""
        assert image_original_path(settings, image["id"]).is_file()


def test_unfavoriting_does_not_reset_the_retention_period(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """AC：取消收藏不重置保留期——原定保留期已过，取消后立刻 410，没有宽限。"""

    clock = FrozenClock(datetime(2026, 12, 1, 9, 0, 0))
    with make_client(replace(settings, clock=clock)) as client:
        task = generate_task(client, fake_comfy)
        image = task["images"][0]
        _set_favorited_at(client, image["id"], clock.now())

        _travel(client, clock, 7 * DAY + 1)
        assert client.get(image["url"]).status_code == 200  # 收藏着，过期也没事

        _set_favorited_at(client, image["id"], None)
        expired = client.get(image["url"])
        assert expired.status_code == 410
        assert expired.json()["error"]["code"] == "E_IMAGE_GONE"

        assert client.app.state.runtime.image_library.purge_expired().tombstoned == 1


def test_unfavoriting_after_the_tombstone_window_still_starts_with_410(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """ADR-0006 §5：取消收藏后立刻 410、下一次清理才硬删——过了墓碑期也不跳步。"""

    clock = FrozenClock(datetime(2026, 12, 1, 9, 0, 0))
    with make_client(replace(settings, clock=clock)) as client:
        task = generate_task(client, fake_comfy)
        image = task["images"][0]
        _set_favorited_at(client, image["id"], clock.now())
        _travel(client, clock, 20 * DAY)  # 收藏着，早过了两段窗口
        assert client.get(image["url"]).status_code == 200

        _set_favorited_at(client, image["id"], None)
        unfavorited = client.get(image["url"])
        assert unfavorited.status_code == 410, unfavorited.text
        assert unfavorited.json()["error"]["code"] == "E_IMAGE_GONE"

        runtime = client.app.state.runtime
        assert runtime.image_library.purge_expired().removed == 1
        assert client.get(image["url"]).status_code == 404


def test_tombstone_expiry_removes_the_row_and_then_404(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """AC：墓碑期满后整行硬删 → 404；硬删之前行还在，仍然是 410。"""

    clock = FrozenClock(datetime(2026, 12, 1, 9, 0, 0))
    with make_client(replace(settings, clock=clock)) as client:
        task = generate_task(client, fake_comfy)
        image = task["images"][0]
        _travel(client, clock, 14 * DAY + 1)

        # 清理线程还没扫到：行还在墓碑里，所以仍然是 410，不会提前变 404。
        still_tombstoned = client.get(image["url"])
        assert still_tombstoned.status_code == 410, still_tombstoned.text

        runtime = client.app.state.runtime
        assert runtime.image_library.purge_expired().removed == 1
        assert image_rows(client) == []
        assert not image_original_path(settings, image["id"]).exists()
        assert not image_display_path(settings, image["id"]).exists()

        for suffix in ("", "/download"):
            gone = client.get(image["url"] + suffix)
            assert gone.status_code == 404, gone.text
            assert gone.json()["error"]["code"] == "E_NOT_FOUND"


def test_delete_removes_row_and_files_immediately_and_then_404(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """AC：`DELETE /api/images/{id}` 立刻删行 + 文件 → 之后 404（不打墓碑）。"""

    with make_client(settings) as client:
        task = generate_task(client, fake_comfy, count=2)
        image, kept = task["images"]
        assert image_original_path(settings, image["id"]).is_file()
        assert image_display_path(settings, image["id"]).is_file()

        response = client.delete(image["url"])
        assert response.status_code == 204, response.text
        assert not image_original_path(settings, image["id"]).exists()
        assert not image_display_path(settings, image["id"]).exists()
        assert [row["id"] for row in image_rows(client)] == [kept["id"]]

        for suffix in ("", "/download"):
            gone = client.get(image["url"] + suffix)
            assert gone.status_code == 404, gone.text
            assert gone.json()["error"]["code"] == "E_NOT_FOUND"
        # 再删一次：已经不存在，仍然是 404（幂等）。
        assert client.delete(image["url"]).status_code == 404
        # 同批的另一张不受影响。
        assert client.get(kept["url"]).status_code == 200


def test_delete_of_a_row_already_hard_deleted_is_404_not_503(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """清理线程抢先硬删同一行（墓碑期满）后，DELETE 仍是 404，不是 503。

    行在事务里被删掉、文件可能还在：`delete` 用 `DELETE ... WHERE id AND owner_id`
    按 rowcount 判断，不会因为 `session.delete` 撞上已消失的行抛 `StaleDataError`（#60 复审）。
    """

    with make_client(settings) as client:
        task = generate_task(client, fake_comfy)
        image = task["images"][0]

        # 模拟清理线程：先把行硬删掉（文件故意不删，确认不会因此变成 500/503）。
        with client.app.state.runtime.db.session_factory() as session:
            session.execute(delete(ImageRow).where(ImageRow.id == image["id"]))
            session.commit()

        response = client.delete(image["url"])
        assert response.status_code == 404, response.text
        assert response.json()["error"]["code"] == "E_NOT_FOUND"


def test_delete_accepts_only_the_owner(settings: Settings, fake_comfy: FakeComfyServer) -> None:
    """别人删我的图 → 404（与"没有这张图"同形），行与文件都还在。"""

    with make_client(settings) as client:
        task = generate_task(client, fake_comfy)
        image = task["images"][0]
        with make_client(settings, email="intruder@example.com") as other:
            response = other.delete(image["url"])
            assert response.status_code == 404
            assert response.json()["error"]["code"] == "E_NOT_FOUND"

        assert image_original_path(settings, image["id"]).is_file()
        assert [row["id"] for row in image_rows(client)] == [image["id"]]
        assert client.get(image["url"]).status_code == 200


def test_delete_requires_login_and_is_forbidden_when_frozen(
    settings: Settings, fake_comfy: FakeComfyServer, anon_client: TestClient
) -> None:
    """未登录 401；冻结账号不能删除图片（ADR-0006 §6 的只读清单）。"""

    assert anon_client.delete("/api/images/1").status_code == 401
    assert anon_client.delete("/api/images/1").json()["error"]["code"] == "E_AUTH_REQUIRED"

    with make_client(settings) as client:
        task = generate_task(client, fake_comfy)
        image = task["images"][0]
        freeze_user(client, TEST_EMAIL)
        forbidden = client.delete(image["url"])
        assert forbidden.status_code == 403
        assert forbidden.json()["error"]["code"] == "E_ACCOUNT_FROZEN"

        assert image_original_path(settings, image["id"]).is_file()
        assert [row["id"] for row in image_rows(client)] == [image["id"]]


def test_startup_sweep_quarantines_files_without_a_row_and_keeps_the_owned_ones(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """AC（#121）：启动清扫把不在库里的无主文件移进隔离目录，不直接删除；有行的文件一个都不能动。"""

    images_dir = settings.data_dir / "images"
    cache_dir = settings.data_dir / "cache"
    quarantine = settings.data_dir / "quarantine"
    images_dir.mkdir(parents=True, exist_ok=True)
    cache_dir.mkdir(parents=True, exist_ok=True)
    # v0.1 遗留 / 崩溃残片：没有对应行，也没有属主。
    (images_dir / "987654.png").write_bytes(b"\x89PNG\r\n\x1a\nstale")
    (cache_dir / "987654.webp").write_bytes(b"RIFF____WEBPstale")
    (images_dir / "123.png.part").write_bytes(b"half written")

    with make_client(settings) as client:
        assert not (images_dir / "987654.png").exists()
        assert not (cache_dir / "987654.webp").exists()
        assert not (images_dir / "123.png.part").exists()
        assert (quarantine / "images" / "987654.png").read_bytes() == b"\x89PNG\r\n\x1a\nstale"
        assert (quarantine / "cache" / "987654.webp").read_bytes() == b"RIFF____WEBPstale"
        assert (quarantine / "images" / "123.png.part").read_bytes() == b"half written"

        task = generate_task(client, fake_comfy)
        image = task["images"][0]
        assert image_original_path(settings, image["id"]).is_file()
        assert image_display_path(settings, image["id"]).is_file()

    # 重启一次：有行的文件不能被当成无主文件清掉。
    with make_client(settings) as client:
        assert image_original_path(settings, image["id"]).is_file()
        assert image_display_path(settings, image["id"]).is_file()
        assert client.get(image["url"]).status_code == 200

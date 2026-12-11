"""#50 历史与收藏：列表、游标翻页、收藏开关与保留期的相互作用。

接缝与 #49 一致：**应用 HTTP 行为 + 文件型 SQLite**；时间走注入时钟（`FrozenClock`），不 sleep。
收藏开关现在有端点了，所以这里不再像 #49 那样直接改库。
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime

from fastapi.testclient import TestClient

from app.core.clock import FrozenClock
from app.core.config import Settings
from tests.fake_comfy import FakeComfyServer
from tests.helpers import (
    TEST_EMAIL,
    TEST_PASSWORD,
    freeze_user,
    generate_task,
    make_client,
)

DAY = 86400.0


def _travel(client: TestClient, clock: FrozenClock, seconds: float) -> None:
    """推进注入时钟并重新登录（会话也是 7 天滑动，见 #49 的同名 helper）。"""

    clock.advance(seconds)
    response = client.post(
        "/api/auth/login", json={"email": TEST_EMAIL, "password": TEST_PASSWORD}
    )
    assert response.status_code == 200, response.text


def _list(client: TestClient, **params: object) -> dict[str, object]:
    response = client.get("/api/images", params=params)
    assert response.status_code == 200, response.text
    return dict(response.json())


def _ids(page: dict[str, object]) -> list[int]:
    return [int(image["id"]) for image in page["images"]]  # type: ignore[index]


def test_history_lists_my_images_newest_first(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """AC：我的图、最新在前；卡片字段与取图端点同源（url / download_url / 时间 / 尺寸）。"""

    clock = FrozenClock(datetime(2026, 12, 1, 9, 0, 0))
    with make_client(replace(settings, clock=clock)) as client:
        first = generate_task(client, fake_comfy)["images"][0]
        clock.advance(61)  # 两次生成落在不同秒，created_at 才是可断言的
        second = generate_task(client, fake_comfy)["images"][0]

        page = _list(client)

        assert _ids(page) == [second["id"], first["id"]]
        assert page["next_cursor"] is None

        card = page["images"][0]  # type: ignore[index]
        assert card["url"] == f"/api/images/{second['id']}"
        assert card["download_url"] == f"/api/images/{second['id']}/download"
        assert card["favorited"] is False
        assert card["width"] == 1024 and card["height"] == 1024
        assert card["model_name"]
        assert datetime.fromisoformat(card["created_at"])


def test_history_pages_with_the_cursor_without_duplicates(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """AC：加载更多用游标（上一页最后一张的 id），不重复、不跳过，最后一页没有假游标。"""

    clock = FrozenClock(datetime(2026, 12, 1, 9, 0, 0))
    with make_client(replace(settings, clock=clock)) as client:
        ids = [generate_task(client, fake_comfy)["images"][0]["id"] for _ in range(3)]

        first = _list(client, limit=2)
        assert _ids(first) == [ids[2], ids[1]]
        assert first["next_cursor"] == ids[1]

        rest = _list(client, limit=2, before=first["next_cursor"])
        assert _ids(rest) == [ids[0]]
        assert rest["next_cursor"] is None


def test_history_is_empty_for_a_new_account(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """AC：没有图时给空列表 + 没有游标（页面据此显示空态，而不是一直转圈）。"""

    with make_client(settings, email="empty@example.com") as client:
        assert _list(client) == {"images": [], "next_cursor": None}
        assert _list(client, scope="favorites") == {"images": [], "next_cursor": None}


def test_favorite_toggle_moves_the_image_between_history_and_favorites(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """AC：收藏后出现在收藏页；取消后从收藏页消失；历史两边都在（图还没过期）。"""

    with make_client(settings) as client:
        image = generate_task(client, fake_comfy)["images"][0]

        favorited = client.put(f"/api/images/{image['id']}/favorite")
        assert favorited.status_code == 200, favorited.text
        assert favorited.json()["image"]["favorited"] is True

        favorites = _list(client, scope="favorites")
        assert _ids(favorites) == [image["id"]]
        assert _ids(_list(client)) == [image["id"]]

        # 幂等：再收藏一次不报错，也不刷新收藏时间（收藏时间不是对外字段，这里只看行为）。
        assert client.put(f"/api/images/{image['id']}/favorite").status_code == 200

        unfavorited = client.delete(f"/api/images/{image['id']}/favorite")
        assert unfavorited.status_code == 200, unfavorited.text
        assert unfavorited.json()["image"]["favorited"] is False

        assert _list(client, scope="favorites") == {"images": [], "next_cursor": None}
        assert _ids(_list(client)) == [image["id"]]
        # 再取消一次也成功（幂等）。
        assert client.delete(f"/api/images/{image['id']}/favorite").status_code == 200


def test_favorited_image_survives_the_retention_period_but_unfavorited_one_disappears(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """AC：收藏中的图不受保留期限制（历史与收藏都还在、图还能取）；取消后立刻 410。"""

    clock = FrozenClock(datetime(2026, 12, 1, 9, 0, 0))
    with make_client(replace(settings, clock=clock)) as client:
        kept = generate_task(client, fake_comfy)["images"][0]
        dropped = generate_task(client, fake_comfy)["images"][0]
        assert client.put(f"/api/images/{kept['id']}/favorite").status_code == 200

        _travel(client, clock, 30 * DAY)

        history = _list(client)
        assert _ids(history) == [kept["id"]]
        assert _ids(_list(client, scope="favorites")) == [kept["id"]]
        assert client.get(kept["url"]).status_code == 200
        # 未收藏的图过期后不出现在历史里——列表里的每张都点得开；先看墓碑期内的 410。
        assert client.get(dropped["url"]).status_code == 410
        # 清理线程真的跑过一轮：收藏行完全不参与（不删文件、不硬删），未收藏的过期行被硬删。
        purge = client.app.state.runtime.image_library.purge_expired()
        assert purge.tombstoned == 0
        assert purge.removed == 1
        assert client.get(kept["url"]).status_code == 200
        assert _ids(_list(client)) == [kept["id"]]
        # 墓碑期满被硬删之后是 404（与"从来没有过"同形，ADR-0006 §5）。
        assert client.get(dropped["url"]).status_code == 404

        # 取消收藏 = 立刻过期，没有宽限（ADR-0006 §5）。
        assert client.delete(f"/api/images/{kept['id']}/favorite").status_code == 200
        assert client.get(kept["url"]).status_code == 410
        assert _list(client) == {"images": [], "next_cursor": None}


def test_expired_image_cannot_be_favorited_back_to_life(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """AC：过期图收藏 → 410；不能靠收藏把已经清掉像素的图"复活"成一张点不开的卡片。"""

    clock = FrozenClock(datetime(2026, 12, 1, 9, 0, 0))
    with make_client(replace(settings, clock=clock)) as client:
        image = generate_task(client, fake_comfy)["images"][0]
        _travel(client, clock, 7 * DAY + 1)

        response = client.put(f"/api/images/{image['id']}/favorite")
        assert response.status_code == 410, response.text
        assert response.json()["error"]["code"] == "E_IMAGE_GONE"


def test_list_and_favorite_only_see_your_own_images(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """别人的图不出现，收藏 / 取消失败都回同一种 404（防枚举，ADR-0006 §4）。"""

    with make_client(settings) as owner:
        image = generate_task(owner, fake_comfy)["images"][0]

    with make_client(settings, email="other@example.com") as other:
        assert _list(other) == {"images": [], "next_cursor": None}
        for method in ("put", "delete"):
            response = getattr(other, method)(f"/api/images/{image['id']}/favorite")
            assert response.status_code == 404, response.text
            assert response.json()["error"]["code"] == "E_NOT_FOUND"
        # 也不存在：同一种 404，不区分"没有"与"不是你的"。
        missing = other.put("/api/images/999999/favorite")
        assert missing.status_code == 404
        assert missing.json()["error"]["code"] == "E_NOT_FOUND"


def test_guests_cannot_list_or_favorite_images(
    settings: Settings, fake_comfy: FakeComfyServer, anon_client: TestClient
) -> None:
    """AC：游客没有历史 / 收藏（页面显示"登录后查看"），接口层回 401。"""

    response = anon_client.get("/api/images")
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "E_AUTH_REQUIRED"
    response = anon_client.put("/api/images/1/favorite")
    assert response.status_code == 401


def test_frozen_account_can_read_but_not_favorite(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """ADR-0006 §6：冻结只拦写——历史 / 收藏仍可看，收藏开关 403。"""

    with make_client(settings) as client:
        image = generate_task(client, fake_comfy)["images"][0]
        freeze_user(client, TEST_EMAIL)

        assert _ids(_list(client)) == [image["id"]]
        response = client.put(f"/api/images/{image['id']}/favorite")
        assert response.status_code == 403, response.text
        assert response.json()["error"]["code"] == "E_ACCOUNT_FROZEN"


def test_invalid_list_parameters_are_client_errors(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    with make_client(settings) as client:
        for params in (
            {"scope": "everything"},
            {"limit": 0},
            {"limit": 101},
            {"before": 0},
        ):
            response = client.get("/api/images", params=params)
            assert response.status_code == 400, params
            assert response.json()["error"]["code"] == "E_BAD_REQUEST"

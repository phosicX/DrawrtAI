"""#71 资产：加入、移出、列表、配额与保留期豁免。

接缝与 #49/#50/#52 一致：**应用 HTTP 行为 + 文件型 SQLite**；时间走注入时钟（`FrozenClock`），
不 sleep。清理线程由用例显式调用 `purge_expired()` 驱动，不靠后台线程抢时间点。

AC 的落点：

- 加入 / 移出 / 列表三个行为可用；重复加入同一张图是**幂等**，不产生重复条目；
- 移出只摘标记：图仍在历史里，并重新受保留期约束（可能当场就过期）；
- 每用户上限走配置（`ASSET_MAX`，默认 200），超出 `E_ASSET_FULL`；
- 保留期清理的判据是"未收藏**且未入资产**"；已入资产的图过了 7 天仍可取回；
- 他人图片一律 404；冻结账号 403；被拦截的图（无图片 id）在服务端被拒绝加入。
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.core.clock import FrozenClock
from app.core.config import Settings
from app.db.models import Asset
from app.services.assets import AssetNotFound
from tests.fake_comfy import HIT, FakeComfyServer
from tests.helpers import (
    TEST_EMAIL,
    freeze_user,
    generate_task,
    image_original_path,
    make_client,
    travel,
)

DAY = 86400.0


def _assets(client: TestClient) -> list[dict[str, object]]:
    response = client.get("/api/assets")
    assert response.status_code == 200, response.text
    return list(response.json()["assets"])


def _ids(items: list[dict[str, object]]) -> list[int]:
    return [int(item["id"]) for item in items]


def _add(client: TestClient, image_id: int) -> dict[str, object]:
    response = client.put(f"/api/assets/{image_id}")
    assert response.status_code == 200, response.text
    return dict(response.json()["asset"])


def _asset_rows(client: TestClient) -> list[dict[str, object]]:
    """直接读 `asset` 表：幂等与"只摘标记"这类结论要看库里的行，而不只是响应。"""

    with client.app.state.runtime.db.engine.connect() as connection:
        rows = connection.execute(select(Asset.id, Asset.image_id, Asset.removed_at))
        return [dict(row._mapping) for row in rows]


def test_add_list_and_remove_round_trip(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """AC：加入后出现在资产里；历史与详情都标 `in_asset`；移出只摘标记、图还在历史里。"""

    with make_client(settings) as client:
        image = generate_task(client, fake_comfy)["images"][0]

        # 还没加入时：列表为空，卡片与详情都标 false。
        assert _assets(client) == []
        history_card = client.get("/api/images").json()["images"][0]
        assert history_card["in_asset"] is False
        assert client.get(f"/api/images/{image['id']}/detail").json()["image"]["in_asset"] is False

        added = _add(client, image["id"])
        assert added["id"] == image["id"]
        # #96：卡片要同时给两套编号——`id` 是图片 id（取图 / 收藏 / 删除 / 移出用），
        # `asset_id` 是 asset 行主键（投稿用）。真库里两者不相等，用例按库里的行核对。
        assert added["asset_id"] == _asset_rows(client)[0]["id"]
        assert added["url"] == image["url"]
        assert added["download_url"] == image["download_url"]
        assert added["in_asset"] is True
        assert added["favorited"] is False
        assert datetime.fromisoformat(str(added["added_at"]))
        # 卡片字段与 §3.6.3 同源：尺寸与模型名直接来自那张图（8001 的默认分辨率是 1024）。
        assert added["width"] == 1024
        assert added["height"] == 1024
        assert added["model_name"]

        assert _ids(_assets(client)) == [image["id"]]
        assert client.get("/api/images").json()["images"][0]["in_asset"] is True
        assert client.get(f"/api/images/{image['id']}/detail").json()["image"]["in_asset"] is True

        removed = client.delete(f"/api/assets/{image['id']}")
        assert removed.status_code == 204, removed.text
        assert removed.content == b""
        assert _assets(client) == []
        # 移出只摘标记：图仍在历史里、仍可取回，只是卡片不再标 in_asset。
        assert client.get(image["url"]).status_code == 200
        assert [card["id"] for card in client.get("/api/images").json()["images"]] == [image["id"]]
        assert client.get("/api/images").json()["images"][0]["in_asset"] is False
        assert client.get(f"/api/images/{image['id']}/detail").json()["image"]["in_asset"] is False
        # 行还在（removed_at 非空），不是删行——这张图的历史与收藏身份都还在。
        assert len(_asset_rows(client)) == 1
        assert _asset_rows(client)[0]["removed_at"] is not None


def test_adding_the_same_image_twice_is_idempotent(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """AC：重复加入不产生重复条目；再移出一次也是 204（同一个请求重复发结论不变）。"""

    with make_client(settings) as client:
        image = generate_task(client, fake_comfy)["images"][0]

        first = _add(client, image["id"])
        second = _add(client, image["id"])

        assert second["id"] == image["id"]
        assert second["added_at"] == first["added_at"]  # 幂等不刷新加入时间
        assert _ids(_assets(client)) == [image["id"]]
        rows = _asset_rows(client)
        assert len(rows) == 1
        assert rows[0]["removed_at"] is None

        assert client.delete(f"/api/assets/{image['id']}").status_code == 204
        assert client.delete(f"/api/assets/{image['id']}").status_code == 204
        assert _assets(client) == []


def test_re_adding_an_asset_whose_file_disappeared_is_still_idempotent(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """AC：重复加入幂等——原件是事后被清理掉的，不该让同一个请求第二次变成 410。

    幂等优先于"能不能交付"：已经在资产里就直接返回那一项；但取图仍按原口径 410，
    不会假装文件还在。
    """

    with make_client(settings) as client:
        image = generate_task(client, fake_comfy)["images"][0]
        _add(client, image["id"])
        image_original_path(settings, image["id"]).unlink()

        again = client.put(f"/api/assets/{image['id']}")
        assert again.status_code == 200, again.text
        assert again.json()["asset"]["id"] == image["id"]
        assert again.json()["asset"]["in_asset"] is True
        assert _ids(_assets(client)) == [image["id"]]
        # 清单不因为幂等而撒谎：文件真的没了，按 id 取图仍是 410。
        assert client.get(image["url"]).status_code == 410


def test_asset_quota_is_enforced_and_a_removal_frees_a_slot(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """AC：每用户上限走配置；满额时新图与"移出后重新加入"都 409 `E_ASSET_FULL`。"""

    with make_client(replace(settings, asset_max=2)) as client:
        images = [generate_task(client, fake_comfy)["images"][0]["id"] for _ in range(3)]

        _add(client, images[0])
        _add(client, images[1])

        full = client.put(f"/api/assets/{images[2]}")
        assert full.status_code == 409, full.text
        assert full.json()["error"]["code"] == "E_ASSET_FULL"

        # 已在资产里的图重复加入不占新名额，所以满额也不会失败。
        _add(client, images[0])

        # 移出一张后空出一个名额；但"重新加入已移出的那张"同样受配额约束。
        assert client.delete(f"/api/assets/{images[1]}").status_code == 204
        _add(client, images[2])
        again = client.put(f"/api/assets/{images[1]}")
        assert again.status_code == 409, again.text
        assert again.json()["error"]["code"] == "E_ASSET_FULL"

        assert client.delete(f"/api/assets/{images[0]}").status_code == 204
        _add(client, images[1])
        assert _ids(_assets(client)) == [images[1], images[2]]


def test_asset_image_is_exempt_from_the_retention_period(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """AC：已入资产的图过了 7 天仍可取回；移出后立刻重新受保留期约束（当场 410）。"""

    clock = FrozenClock(datetime(2026, 12, 1, 9, 0, 0))
    with make_client(replace(settings, clock=clock)) as client:
        image = generate_task(client, fake_comfy)["images"][0]
        _add(client, image["id"])

        travel(client, clock, 30 * DAY)

        # 30 天了，但资产里：取图 / 下载 / 详情 / 历史都还在。
        assert client.get(image["url"]).status_code == 200
        assert client.get(image["url"] + "/download").status_code == 200
        assert client.get(f"/api/images/{image['id']}/detail").status_code == 200
        assert _ids(client.get("/api/images").json()["images"]) == [image["id"]]

        # 清理线程完全跳过它：既不删文件清提示词，也不硬删行。
        purge = client.app.state.runtime.image_library.purge_expired()
        assert purge.tombstoned == 0
        assert purge.removed == 0
        assert client.get(image["url"]).status_code == 200

        # 移出资产 = 立刻回到"未收藏且已过保留期"：410，下一轮清理硬删，之后 404。
        assert client.delete(f"/api/assets/{image['id']}").status_code == 204
        gone = client.get(image["url"])
        assert gone.status_code == 410, gone.text
        assert gone.json()["error"]["code"] == "E_IMAGE_GONE"
        assert client.get("/api/images").json()["images"] == []
        purge = client.app.state.runtime.image_library.purge_expired()
        assert purge.removed == 1
        assert client.get(image["url"]).status_code == 404


def test_an_image_that_already_expired_cannot_be_added(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """AC：过期优先——像素已清理的图不能靠"加入资产"复活成一张点不开的卡片（410）。"""

    clock = FrozenClock(datetime(2026, 12, 1, 9, 0, 0))
    with make_client(replace(settings, clock=clock)) as client:
        image = generate_task(client, fake_comfy)["images"][0]

        travel(client, clock, 7 * DAY + 1)

        response = client.put(f"/api/assets/{image['id']}")
        assert response.status_code == 410, response.text
        assert response.json()["error"]["code"] == "E_IMAGE_GONE"
        assert _assets(client) == []


def test_assets_are_private_to_their_owner(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """AC：他人的图一律 404（与"不存在"同形，防枚举）；资产列表只含自己的图。"""

    with make_client(settings) as owner:
        image = generate_task(owner, fake_comfy)["images"][0]
        _add(owner, image["id"])

    with make_client(settings, email="other@example.com") as other:
        for call in (
            lambda: other.put(f"/api/assets/{image['id']}"),
            lambda: other.delete(f"/api/assets/{image['id']}"),
        ):
            response = call()
            assert response.status_code == 404, response.text
            assert response.json()["error"]["code"] == "E_NOT_FOUND"
        missing = other.put("/api/assets/999999")
        assert missing.status_code == 404
        assert missing.json()["error"]["code"] == "E_NOT_FOUND"
        assert _assets(other) == []


def test_asset_not_found_from_the_service_becomes_404(
    settings: Settings,
    fake_comfy: FakeComfyServer,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """交叉审 B1：服务层的 `AssetNotFound`（图片被并发硬删 / 标记行找不到图片行）必须翻成 404。

    这条分支落到全局兜底时是 `503 E_COMFY_DOWN`——错误码与 §5.1 的契约、以及"没有这张图"
    的语义都不符。直接让服务层抛它，只验路由的翻译。
    """

    with make_client(settings) as client:
        runtime = client.app.state.runtime

        def boom(image_id: int, owner_id: int) -> None:
            raise AssetNotFound(str(image_id))

        monkeypatch.setattr(runtime.assets, "add", boom)
        response = client.put("/api/assets/12345")

        assert response.status_code == 404, response.text
        assert response.json()["error"]["code"] == "E_NOT_FOUND"
        assert response.json()["error"]["detail"] == {"image_id": 12345}


def test_guests_cannot_list_or_change_assets(
    settings: Settings, fake_comfy: FakeComfyServer, anon_client: TestClient
) -> None:
    """AC：资产端点全部需要登录；游客 401，不泄露存在性。"""

    assert anon_client.get("/api/assets").status_code == 401
    assert anon_client.put("/api/assets/1").status_code == 401
    assert anon_client.delete("/api/assets/1").status_code == 401
    assert anon_client.get("/api/assets").json()["error"]["code"] == "E_AUTH_REQUIRED"


def test_frozen_account_can_read_but_not_change_assets(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """ADR-0006 §6：冻结只拦写——资产列表仍可看，加入与移出 403。"""

    with make_client(settings) as client:
        image = generate_task(client, fake_comfy)["images"][0]
        _add(client, image["id"])
        freeze_user(client, TEST_EMAIL)

        assert _ids(_assets(client)) == [image["id"]]
        for response in (
            client.put(f"/api/assets/{image['id']}"),
            client.delete(f"/api/assets/{image['id']}"),
        ):
            assert response.status_code == 403, response.text
            assert response.json()["error"]["code"] == "E_ACCOUNT_FROZEN"


def test_a_blocked_image_has_no_server_side_way_into_the_assets(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """AC：被拦截的图没有图片 id；服务端按"不存在"拒绝，靠的是行不存在，不是前端藏按钮。"""

    with make_client(settings) as client:
        task = generate_task(client, fake_comfy, scenario=HIT, expected_status="blocked")
        blocked = task["images"][0]
        assert blocked["id"] is None
        assert blocked["blocked"] is True
        assert blocked["url"] == "/censored.jpg"

        # 命中图没有行、没有 id：拿任何 id 去加都只能得到"不存在"。
        assert client.put(f"/api/assets/{blocked['ordinal']}").status_code == 404
        assert client.put("/api/assets/1").status_code == 404
        assert _assets(client) == []
        with client.app.state.runtime.db.engine.connect() as connection:
            assert connection.scalar(select(func.count()).select_from(Asset)) == 0


def test_asset_list_is_newest_added_first(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """列表按"本次加入"的时间倒序；移出后重新加入会把它顶到最前。"""

    clock = FrozenClock(datetime(2026, 12, 1, 9, 0, 0))
    with make_client(replace(settings, clock=clock)) as client:
        first = generate_task(client, fake_comfy)["images"][0]["id"]
        clock.advance(60)
        second = generate_task(client, fake_comfy)["images"][0]["id"]

        _add(client, first)
        clock.advance(60)
        _add(client, second)
        assert _ids(_assets(client)) == [second, first]

        assert client.delete(f"/api/assets/{first}").status_code == 204
        clock.advance(60)
        _add(client, first)
        assert _ids(_assets(client)) == [first, second]


def test_deleting_the_image_also_drops_its_asset_mark(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """删除图片（§3.6.2）是用户明确要求销毁：资产行不能留在一个不存在的图后面。"""

    with make_client(settings) as client:
        image = generate_task(client, fake_comfy)["images"][0]
        _add(client, image["id"])

        assert client.delete(f"/api/images/{image['id']}").status_code == 204

        assert _assets(client) == []
        assert _asset_rows(client) == []
        # 之后再移出这张"从没入过资产"的图：404（行已经随图片级联删掉了）。
        late = client.delete(f"/api/assets/{image['id']}")
        assert late.status_code == 404
        assert late.json()["error"]["code"] == "E_NOT_FOUND"
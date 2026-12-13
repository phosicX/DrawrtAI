"""#72 4 倍超分：新图 + 父指针、幂等、不过 L2、上传有界、展示 2048 / 下载 4096。

接缝与 #48/#52 一致：**应用 HTTP 行为 + 文件型 SQLite + 假 ComfyUI**。假服务实现了
`POST /upload/image`，并且超分剧本会按"上传的源图 ×4"生成产物尺寸——这样端到端用例能
断言 4 倍与 2048/4096 那条规格，不需要在测试里塞一张真的 4096 图。

真机那一次放在 `tests/test_gpu_smoke.py`（`@pytest.mark.gpu`）。
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime
from io import BytesIO

import pytest
from fastapi.testclient import TestClient
from PIL import Image as PILImage

from app.core.clock import FrozenClock
from app.core.config import Settings
from app.services.images import DISPLAY_MAX_EDGE, ImageNotFound, ImageStore
from tests.fake_comfy import FakeComfyServer
from tests.helpers import (
    TEST_EMAIL,
    TEST_PASSWORD,
    error_code,
    freeze_user,
    generate_task,
    image_rows,
    make_client,
    wait_for_terminal,
)

DAY = 86400.0


def _source(client: TestClient, fake_comfy: FakeComfyServer) -> dict:
    """先出一张普通图，作为超分的源图。"""

    return generate_task(client, fake_comfy)["images"][0]


def _upscale(client: TestClient, image_id: int) -> dict:
    response = client.post(f"/api/images/{image_id}/upscale")
    assert response.status_code == 202, response.text
    return dict(response.json())


def _wait(client: TestClient, submitted: dict) -> dict:
    assert submitted["task_id"] is not None, submitted
    return wait_for_terminal(client, str(submitted["task_id"]))


def _rows(client: TestClient) -> dict[int, dict]:
    return {int(row["id"]): row for row in image_rows(client)}


def test_upscale_creates_a_new_row_with_the_parent_pointer(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """AC：产物是新行（不是覆盖源图），元数据抄源图、尺寸是真实的 4 倍，父指针指向源图。"""

    with make_client(settings) as client:
        source = _source(client, fake_comfy)
        task = _wait(client, _upscale(client, source["id"]))

        assert task["status"] == "completed", task
        assert task["kind"] == "upscale"
        assert task["error"] is None
        # AC：假 ComfyUI 执行超分时**不带判定字段**（真机只为跑过的节点写 outputs）。
        upscale_workflow = fake_comfy.fake.requests[-1]["prompt"]
        assert "ApplyNudenet" not in {
            node.get("class_type") for node in upscale_workflow.values()
        }
        assert len(task["images"]) == 1
        product = task["images"][0]
        # AC：产物没有超分入口；任务响应用它驱动结果区的按钮显隐。
        assert product["upscalable"] is False
        assert product["id"] != source["id"]

        rows = _rows(client)
        assert rows[int(product["id"])]["kind"] == "upscale"
        assert rows[int(product["id"])]["parent_image_id"] == source["id"]
        assert rows[int(product["id"])]["owner_id"] == rows[int(source["id"])]["owner_id"]
        # 产物是同一张图的放大版：生成的元数据原样继承（投稿快照要用它）。
        for column in (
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
            "mode",
        ):
            assert rows[int(product["id"])][column] == rows[int(source["id"])][column]
        # 假服务按"上传的源图 ×4"出图。行的宽高取**真实像素**（PNG 头），不是拿源图行里的
        # 元数据乘 4 猜：假服务的源图是 1×1 的小 PNG，而它行里记的是请求的 1024。
        with PILImage.open(BytesIO(client.get(source["download_url"]).content)) as image:
            source_pixels = image.size
        assert (rows[int(product["id"])]["width"], rows[int(product["id"])]["height"]) == (
            source_pixels[0] * 4,
            source_pixels[1] * 4,
        )


def test_detail_reports_upscalable_and_the_existing_product_id(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """AC：详情返回可超分标记与已有产物 id；产物自己不可再超分。"""

    with make_client(settings) as client:
        source = _source(client, fake_comfy)

        before = client.get(f"/api/images/{source['id']}/detail").json()["image"]
        assert before["upscalable"] is True
        assert before["upscale_image_id"] is None

        product = _wait(client, _upscale(client, source["id"]))["images"][0]

        after = client.get(f"/api/images/{source['id']}/detail").json()["image"]
        assert after["upscalable"] is True
        assert after["upscale_image_id"] == product["id"]

        product_detail = client.get(f"/api/images/{product['id']}/detail").json()["image"]
        assert product_detail["upscalable"] is False
        assert product_detail["upscale_image_id"] is None


def test_upscale_never_parses_an_image_verdict(
    settings: Settings, fake_comfy: FakeComfyServer, monkeypatch
) -> None:
    """AC：超分不重新过 L2，靠父指针留追溯链——证明它根本没调用判定解析。

    超分模板里没有 `ApplyNudenet` 节点；如果走生成那条路，会被"判定缺失 = 拒绝"
    （ADR-0002 决定 6）误杀。这里把判定解析改成直接失败：任务仍然要 completed。
    """

    with make_client(settings) as client:
        # 生成这一步当然要判读，所以先出图，再让判读函数爆炸。
        source = _source(client, fake_comfy)

        def explode(*args: object, **kwargs: object) -> None:
            raise AssertionError("超分任务不应当调用 parse_verdicts（ADR-0008 决定 6）")

        monkeypatch.setattr("app.services.queue.parse_verdicts", explode)
        # 显式断言用同一个符号：避免有人把 import 改成函数内导入后这条测试静默失效。
        import app.services.queue as queue_module

        assert queue_module.parse_verdicts is explode

        task = _wait(client, _upscale(client, source["id"]))
        assert task["status"] == "completed", task
        assert task["images"][0]["id"] is not None


def test_a_second_request_returns_the_same_product_and_does_not_run_again(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """AC：重复请求返回同一产物 id，不重复跑（同样的输入、同样的模型，白占 10s 队列）。"""

    with make_client(settings) as client:
        source = _source(client, fake_comfy)
        first = _upscale(client, source["id"])
        product = _wait(client, first)["images"][0]
        prompts_before = len(fake_comfy.fake.prompt_ids)
        uploads_before = list(fake_comfy.fake.upload_names)

        second = _upscale(client, source["id"])

        assert second["task_id"] is None
        assert second["image_id"] == product["id"]
        assert len(fake_comfy.fake.prompt_ids) == prompts_before
        assert fake_comfy.fake.upload_names == uploads_before
        assert sum(1 for row in image_rows(client) if row["kind"] == "upscale") == 1


def test_a_second_request_while_running_reuses_the_same_task(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """同一张源图还在排队 / 在跑时再点：返回同一个 task_id，ComfyUI 只跑一次。"""

    with make_client(settings) as client:
        source = _source(client, fake_comfy)
        fake_comfy.fake.hold()
        try:
            first = _upscale(client, source["id"])
            second = _upscale(client, source["id"])
            assert first["task_id"] is not None
            assert second["task_id"] == first["task_id"]
        finally:
            fake_comfy.fake.release()
        product = _wait(client, first)["images"][0]
        assert sum(1 for row in image_rows(client) if row["kind"] == "upscale") == 1
        # 第一次那份产物就是唯一的产物：父指针唯一索引不是"靠应用层判断"。
        assert _rows(client)[int(product["id"])]["parent_image_id"] == source["id"]


def test_the_source_is_uploaded_under_one_fixed_name(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """AC：ComfyUI 输入侧每张源图最多留一个文件（固定文件名 + 覆盖），不无限堆积。

    产物被删除后名额释放，再超分一次是"同一张源图的第二次上传"——它必须覆盖同一个名字，
    而不是像没开 overwrite 那样堆出 ` (1)` 副本。
    """

    with make_client(settings) as client:
        source = _source(client, fake_comfy)
        expected = f"drawrtai_up_{source['id']}.png"

        product = _wait(client, _upscale(client, source["id"]))["images"][0]
        assert fake_comfy.fake.upload_names == [expected]
        assert list(fake_comfy.fake.uploads) == [expected]

        assert client.delete(f"/api/images/{product['id']}").status_code == 204

        # 删除产物 → 名额自然释放（ADR-0008 后果：删除是用户明确要销毁）。
        assert client.get(f"/api/images/{source['id']}/detail").json()["image"][
            "upscale_image_id"
        ] is None
        again = _wait(client, _upscale(client, source["id"]))["images"][0]
        assert _rows(client)[int(again["id"])]["parent_image_id"] == source["id"]
        assert fake_comfy.fake.upload_names == [expected, expected]
        assert list(fake_comfy.fake.uploads) == [expected]


def test_a_product_cannot_be_upscaled_again(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """AC：产物没有超分入口——服务端也不许，404/410 之外要给出"这个动作不适用"（400）。"""

    with make_client(settings) as client:
        source = _source(client, fake_comfy)
        product = _wait(client, _upscale(client, source["id"]))["images"][0]

        response = client.post(f"/api/images/{product['id']}/upscale")

        assert response.status_code == 400, response.text
        assert error_code(response) == "E_BAD_REQUEST"


def test_the_product_behaves_like_any_other_image(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """AC：产物可收藏（它是一张正常的图，只是没有超分入口）。"""

    with make_client(settings) as client:
        source = _source(client, fake_comfy)
        product = _wait(client, _upscale(client, source["id"]))["images"][0]

        response = client.put(f"/api/images/{product['id']}/favorite")

        assert response.status_code == 200, response.text
        assert response.json()["image"]["upscalable"] is False
        favorites = client.get("/api/images", params={"scope": "favorites"}).json()
        assert [item["id"] for item in favorites["images"]] == [product["id"]]


def test_the_assets_panel_reports_which_cards_can_be_upscaled(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """AC1 的第五处入口（资产）：卡片同样带 `upscalable`，产物那张不能超分。

    资产面板复用 gallery.js 的同一份 `onUpscale` + `canUpscale`（#71 的 `galleryActions`），
    所以这里只要证明**数据**到位：源图 true、产物 false。
    """

    with make_client(settings) as client:
        source = _source(client, fake_comfy)
        product = _wait(client, _upscale(client, source["id"]))["images"][0]
        assert client.put(f"/api/assets/{source['id']}").status_code == 200
        assert client.put(f"/api/assets/{product['id']}").status_code == 200

        assets = client.get("/api/assets").json()["assets"]

        assert {item["id"]: item["upscalable"] for item in assets} == {
            source["id"]: True,
            product["id"]: False,
        }


def test_store_upscale_refuses_another_users_image_even_when_a_product_exists(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """交叉审提示：已有产物时也不能把别人的产物 id 交出去。

    路由今天已经先校验过属主，走不到这条分支；但 `store_upscale` 是服务层方法，隐含契约是
    "不是你的就别返回 id"——顺序错了就变成"把别人的图片 id 当返回值"。
    """

    buffer = BytesIO()
    PILImage.new("RGB", (2, 2), (1, 2, 3)).save(buffer, format="PNG")
    with make_client(settings) as client:
        source = _source(client, fake_comfy)
        _wait(client, _upscale(client, source["id"]))
        library = client.app.state.runtime.image_library

        with pytest.raises(ImageNotFound):
            library.store_upscale(
                source["id"], 999_999, task_id="foreign", data=buffer.getvalue()
            )


def test_an_expired_product_does_not_block_a_new_upscale(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """产物按自己的保留期过期后：详情不再指向它，再超分复用那一行而不是被唯一索引卡住。

    ADR-0008 决定 2：保留期从产物自己的 `created_at` 起算；决定 3：源图 1:0..1 产物由唯一索引
    兜底。两条叠在一起时，"收藏源图 → 产物过期 → 再超分一次"不能被一行墓碑卡满 14 天。
    """

    clock = FrozenClock(datetime(2026, 12, 1, 9, 0, 0))
    with make_client(replace(settings, clock=clock)) as client:
        source = _source(client, fake_comfy)
        # 只收藏源图：产物不收藏，7 天后自己过期。
        assert client.put(f"/api/images/{source['id']}/favorite").status_code == 200
        product = _wait(client, _upscale(client, source["id"]))["images"][0]

        clock.advance(7 * DAY + 1)
        assert client.post(
            "/api/auth/login", json={"email": TEST_EMAIL, "password": TEST_PASSWORD}
        ).status_code == 200

        detail = client.get(f"/api/images/{source['id']}/detail").json()["image"]
        assert detail["upscalable"] is True
        # 过期产物不再算"已有产物"：否则页面会给出一个点开就 410 的「查看超分产物」。
        assert detail["upscale_image_id"] is None

        again = _wait(client, _upscale(client, source["id"]))["images"][0]

        # 唯一索引不允许同一源图两行 → 过期产物的行被原地重写成新产物（还是同一个 id）。
        assert again["id"] == product["id"]
        assert sum(1 for row in image_rows(client) if row["kind"] == "upscale") == 1
        rows = _rows(client)
        assert rows[int(again["id"])]["parent_image_id"] == source["id"]
        assert (
            rows[int(again["id"])]["positive_prompt"]
            == rows[int(source["id"])]["positive_prompt"]
        )
        # 重写之后它又取得到了（不再是墓碑）。
        assert client.get(again["url"]).status_code == 200
        assert client.get(again["download_url"]).status_code == 200


def test_an_expired_source_is_gone(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """AC：源图过期 410（超分的输入必须真的可读，不能拿墓碑行去排任务）。"""

    clock = FrozenClock(datetime(2026, 12, 1, 9, 0, 0))
    with make_client(replace(settings, clock=clock)) as client:
        source = _source(client, fake_comfy)

        clock.advance(7 * DAY + 1)
        # 会话也一起滑走了：重新登录（与 #49/#52 的 _travel 同源）。
        assert client.post(
            "/api/auth/login", json={"email": TEST_EMAIL, "password": TEST_PASSWORD}
        ).status_code == 200

        response = client.post(f"/api/images/{source['id']}/upscale")

        assert response.status_code == 410, response.text
        assert error_code(response) == "E_IMAGE_GONE"


def test_a_frozen_account_cannot_upscale(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """AC：冻结 403（超分是生成类写操作，ADR-0006 §6）。"""

    with make_client(settings) as client:
        source = _source(client, fake_comfy)
        freeze_user(client, TEST_EMAIL)

        response = client.post(f"/api/images/{source['id']}/upscale")

        assert response.status_code == 403, response.text
        assert error_code(response) == "E_ACCOUNT_FROZEN"


def test_other_users_image_and_a_missing_image_are_the_same_not_found(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """AC：别人的图与不存在的图同一种 404（防枚举，与取图同一口径）。"""

    with make_client(settings) as owner:
        source = _source(owner, fake_comfy)

    with make_client(settings, email="intruder@example.com") as other:
        intruder = other.post(f"/api/images/{source['id']}/upscale")
        missing = other.post("/api/images/999999/upscale")
        assert intruder.status_code == 404
        assert missing.status_code == 404
        assert error_code(intruder) == "E_NOT_FOUND"
        assert intruder.json()["error"]["message"] == missing.json()["error"]["message"]


def test_an_upload_failure_maps_to_comfy_down(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """AC：ComfyUI 失败映射 `E_COMFY_DOWN`（上传接口不可用时整条超分链路不可用）。"""

    with make_client(settings) as client:
        source = _source(client, fake_comfy)
        fake_comfy.fake.upload_status = 500
        try:
            task = _wait(client, _upscale(client, source["id"]))
        finally:
            fake_comfy.fake.upload_status = None

        assert task["status"] == "failed", task
        assert task["error"]["code"] == "E_COMFY_DOWN"


def test_the_queue_estimate_uses_the_upscale_rate(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """ADR-0008 后果：10s 的超分不能被当成 15s×N 的出图任务报给排队用户。"""

    tuned = replace(settings, wait_per_image_s=15, wait_per_upscale_s=10)
    with make_client(tuned) as client:
        first_source = _source(client, fake_comfy)
        second_source = _source(client, fake_comfy)
        fake_comfy.fake.hold()
        try:
            first = _upscale(client, first_source["id"])
            second = _upscale(client, second_source["id"])
            # 前方只有一个超分任务：按超分口径是 10s（允许已经跑了 1s 的截断）。
            assert 9 <= second["estimated_wait_s"] <= 10, second
        finally:
            fake_comfy.fake.release()
        _wait(client, first)
        _wait(client, second)


def test_the_display_image_is_capped_at_2048_while_the_download_stays_original(
    settings: Settings,
) -> None:
    """AC：展示图长边 2048 的 WEBP，下载给 4096 的 PNG（原件字节一个不变）。

    这里直接打 `ImageStore`：4 倍是模板的行为，展示放大的转码输出就够了；真的 4096 用例
    放在 `@pytest.mark.gpu` 冒烟里。
    """

    store = ImageStore(settings)
    buffer = BytesIO()
    PILImage.new("RGB", (4096, 4096), (12, 34, 56)).save(buffer, format="PNG")
    original = buffer.getvalue()
    store.write_original(7, original)

    display = store.read_display(7)
    with PILImage.open(BytesIO(display)) as image:
        assert image.format == "WEBP"
        assert max(image.size) == DISPLAY_MAX_EDGE

    assert store.read_original(7) == original


def test_the_product_download_is_a_png_and_the_display_is_a_webp(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """取图两个端点对产物同样成立：展示走 WEBP 缓存，下载给 PNG 原件。"""

    with make_client(settings) as client:
        source = _source(client, fake_comfy)
        product = _wait(client, _upscale(client, source["id"]))["images"][0]

        display = client.get(product["url"])
        download = client.get(product["download_url"])

        assert display.status_code == 200, display.text
        assert display.headers["content-type"] == "image/webp"
        assert download.status_code == 200, download.text
        assert download.content.startswith(b"\x89PNG")
        assert f'drawrtai-{product["id"]}.png' in download.headers["content-disposition"]

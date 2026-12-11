"""#52 图片详情：完整元数据、属主、过期与游客口径。

接缝与 #50 一致：**应用 HTTP 行为 + 文件型 SQLite**；时间走注入时钟（`FrozenClock`），不 sleep。
详情只读，不新增写路径：收藏开关仍走 §3.6.4 的唯一实现。
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime

from fastapi.testclient import TestClient

from app.core.clock import FrozenClock
from app.core.config import Settings
from app.services.prompt import MANDATORY_NEGATIVES
from tests.fake_comfy import FakeComfyServer
from tests.helpers import (
    TEST_EMAIL,
    TEST_PASSWORD,
    freeze_user,
    generate_task,
    image_original_path,
    make_client,
)

DAY = 86400.0


def _detail(client: TestClient, image_id: int) -> dict[str, object]:
    response = client.get(f"/api/images/{image_id}/detail")
    assert response.status_code == 200, response.text
    return dict(response.json()["image"])


def _travel(client: TestClient, clock: FrozenClock, seconds: float) -> None:
    """推进注入时钟并重新登录（会话也是滑动过期，与 #49/#50 的 helper 同源）。"""

    clock.advance(seconds)
    response = client.post(
        "/api/auth/login", json={"email": TEST_EMAIL, "password": TEST_PASSWORD}
    )
    assert response.status_code == 200, response.text


def test_detail_returns_every_generation_parameter_of_my_image(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """AC：模型、正负提示词、steps、cfg、sampler、scheduler、denoise、seed、尺寸全都对得上。"""

    with make_client(settings) as client:
        task = generate_task(
            client,
            fake_comfy,
            mode="advanced",
            prompt="a cat reading a book",
            negative_prompt="lowres, blurry",
            model="Anima_base-v1.0",
            width=768,
            height=1024,
            seed=42,
            steps=12,
            cfg=4.5,
            sampler_name="dpmpp_2m",
            scheduler="karras",
            denoise=0.75,
        )
        image = task["images"][0]
        detail = _detail(client, image["id"])

        assert detail["id"] == image["id"]
        # 取图 / 下载地址与任务响应同源，页面不自己拼。
        assert detail["url"] == image["url"]
        assert detail["download_url"] == image["download_url"]
        assert detail["width"] == 768 and detail["height"] == 1024
        assert detail["model"] == "Anima_base-v1.0"
        assert detail["model_name"] == "Anima_base-v1.0"
        assert detail["prompt"] == "a cat reading a book"
        assert detail["negative_prompt"] == "lowres, blurry"
        assert detail["steps"] == 12
        assert detail["cfg"] == 4.5
        assert detail["sampler"] == "dpmpp_2m"
        assert detail["scheduler"] == "karras"
        assert detail["denoise"] == 0.75
        # AC：「复用参数」保留原 seed，所以详情必须是落库的那个值，不能是随机的。
        assert detail["seed"] == 42
        assert detail["mode"] == "advanced"
        assert detail["favorited"] is False
        assert datetime.fromisoformat(str(detail["created_at"]))


def test_negative_prompt_never_exposes_the_service_mandatory_words(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """AC：负向提示词里不含服务端强制负向词（那七个词只在生成时拼，不落库）。"""

    with make_client(settings) as client:
        advanced = generate_task(
            client, fake_comfy, mode="advanced", negative_prompt="lowres, blurry"
        )
        normal = generate_task(client, fake_comfy)

        for task in (advanced, normal):
            detail = _detail(client, task["images"][0]["id"])
            terms = [
                term.strip().lower()
                for term in str(detail["negative_prompt"]).split(",")
                if term.strip()
            ]
            assert not (set(terms) & {word.lower() for word in MANDATORY_NEGATIVES})
        # 普通模式展示的是改写产物（页面看到的那一份），不是原始输入、也不是最终发送串。
        assert _detail(client, normal["images"][0]["id"])["negative_prompt"] == (
            normal["rewritten"]["negative"]
        )
        assert _detail(client, advanced["images"][0]["id"])["negative_prompt"] == (
            "lowres, blurry"
        )


def test_detail_reflects_the_favorite_toggle(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """详情与收藏开关同源：收藏后详情里 favorited=true，取消后回到 false。"""

    with make_client(settings) as client:
        image = generate_task(client, fake_comfy)["images"][0]

        assert client.put(f"/api/images/{image['id']}/favorite").status_code == 200
        assert _detail(client, image["id"])["favorited"] is True

        assert client.delete(f"/api/images/{image['id']}/favorite").status_code == 200
        assert _detail(client, image["id"])["favorited"] is False


def test_other_users_image_and_missing_image_are_the_same_not_found(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """AC：只有属主能看详情；别人的图与不存在的图同一种 404（防枚举）。"""

    with make_client(settings) as owner:
        image = generate_task(owner, fake_comfy)["images"][0]

    with make_client(settings, email="intruder@example.com") as other:
        intruder = other.get(f"/api/images/{image['id']}/detail")
        missing = other.get("/api/images/999999/detail")
        assert intruder.status_code == 404
        assert missing.status_code == 404
        assert intruder.json()["error"]["code"] == "E_NOT_FOUND"
        assert intruder.json()["error"]["message"] == missing.json()["error"]["message"]


def test_detail_requires_login_but_a_frozen_account_can_still_read(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """ADR-0006 §6：详情是读操作，冻结账号仍能看自己的图；游客 401。"""

    with make_client(settings) as client:
        image = generate_task(client, fake_comfy)["images"][0]

        with make_client(settings, login=False) as anon:
            response = anon.get(f"/api/images/{image['id']}/detail")
            assert response.status_code == 401
            assert response.json()["error"]["code"] == "E_AUTH_REQUIRED"

        freeze_user(client, TEST_EMAIL)
        assert _detail(client, image["id"])["id"] == image["id"]


def test_detail_is_gone_when_the_original_file_disappeared(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """§3.6.5 与 §3.5 同一口径：行还在但原件没了也是 410，详情不能打开一张取不到的图。"""

    with make_client(settings) as client:
        image = generate_task(client, fake_comfy)["images"][0]
        image_original_path(settings, image["id"]).unlink()

        response = client.get(f"/api/images/{image['id']}/detail")
        assert response.status_code == 410, response.text
        assert response.json()["error"]["code"] == "E_IMAGE_GONE"


def test_expired_image_has_no_detail(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """AC：过期图没有可看的详情（410），与取图同一口径；硬删之后是 404。"""

    clock = FrozenClock(datetime(2026, 12, 1, 9, 0, 0))
    with make_client(replace(settings, clock=clock)) as client:
        image = generate_task(client, fake_comfy)["images"][0]

        _travel(client, clock, 7 * DAY + 1)
        gone = client.get(f"/api/images/{image['id']}/detail")
        assert gone.status_code == 410, gone.text
        assert gone.json()["error"]["code"] == "E_IMAGE_GONE"

        _travel(client, clock, 7 * DAY)
        client.app.state.runtime.image_library.purge_expired()
        assert client.get(f"/api/images/{image['id']}/detail").status_code == 404
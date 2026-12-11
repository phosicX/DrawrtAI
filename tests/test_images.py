"""#48 图片落库与归属：按 id 取图（只认属主）、展示图懒转码、行与文件同生共死。

全部在 HTTP 接缝上测（页面拿到的字节与状态码），另有一处直接查 `image` 表：
"一行记录带元数据"没有读接口（图片详情是 #52），只有库是它的观察面。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from PIL import Image

from app.core.config import Settings
from app.services import images as images_module
from tests.fake_comfy import HIT_PARTIAL, SUCCESS, VERDICT_MISSING, FakeComfyServer
from tests.helpers import image_rows, make_client, wait_for_terminal


def _run_task(
    client: TestClient, fake_comfy: FakeComfyServer, *, scenario: str = SUCCESS, **payload: Any
) -> dict[str, Any]:
    fake_comfy.fake.reset(scenario)
    body: dict[str, Any] = {"prompt": "a cat reading a book in a library", "count": 1}
    body.update(payload)
    response = client.post("/api/generate", json=body)
    assert response.status_code == 202, response.text
    task = wait_for_terminal(client, response.json()["task_id"])
    assert task["status"] in {"completed", "blocked"}, task
    return task


def _original(settings: Settings, image_id: int) -> Path:
    return settings.data_dir / "images" / f"{image_id}.png"


def _cached(settings: Settings, image_id: int) -> Path:
    return settings.data_dir / "cache" / f"{image_id}.webp"


def _rows(client: TestClient) -> list[dict[str, Any]]:
    """直接读 `image` 表：图片元数据目前唯一的观察面（详情接口是 #52）。"""

    return image_rows(client)


def _me(client: TestClient) -> dict[str, Any]:
    response = client.get("/api/auth/me")
    assert response.status_code == 200, response.text
    return dict(response.json()["user"])


def test_display_image_is_webp_and_leaves_the_png_original_alone(
    client: TestClient, fake_comfy: FakeComfyServer, settings: Settings
) -> None:
    task = _run_task(client, fake_comfy)
    image_id = task["images"][0]["id"]
    assert isinstance(image_id, int)
    original = _original(settings, image_id)
    before = original.read_bytes()

    response = client.get(task["images"][0]["url"])

    assert response.status_code == 200
    assert response.headers["content-type"] == "image/webp"
    assert response.content[:4] == b"RIFF"
    assert response.content[8:12] == b"WEBP"
    # 展示图是从原件派生的：`var/images/` 里必须还是 ComfyUI 给的那个 PNG。
    assert original.read_bytes() == before
    assert original.read_bytes().startswith(b"\x89PNG")

    cached = _cached(settings, image_id)
    assert cached.is_file()
    with Image.open(cached) as image:
        assert image.format == "WEBP"
        assert image.size == (1, 1)  # 假服务出的是 1×1 PNG，尺寸必须被原样保留


def test_second_request_reuses_the_cache(
    client: TestClient,
    fake_comfy: FakeComfyServer,
    settings: Settings,
    monkeypatch: Any,
) -> None:
    task = _run_task(client, fake_comfy)
    image_id = task["images"][0]["id"]
    # 落库时就预热过展示图；删掉它再验"第一次重建、第二次命中"。
    _cached(settings, image_id).unlink()
    transcodes: list[Path] = []
    real = images_module._transcode_to_webp

    def spy(png: Path, dest: Path) -> None:
        transcodes.append(png)
        real(png, dest)

    monkeypatch.setattr(images_module, "_transcode_to_webp", spy)

    first = client.get(task["images"][0]["url"])
    webp = _cached(settings, image_id)
    stamp = webp.stat().st_mtime_ns
    second = client.get(task["images"][0]["url"])

    assert transcodes == [_original(settings, image_id)]
    assert second.content == first.content
    assert webp.stat().st_mtime_ns == stamp  # 第二次没有重写缓存


def test_each_image_gets_its_own_original_and_display_copy(
    client: TestClient, fake_comfy: FakeComfyServer, settings: Settings
) -> None:
    """AC：通过审核的图 = 一行 + PNG 原件 + WEBP 展示图（落库时就把展示图物化出来）。"""

    task = _run_task(client, fake_comfy, count=3)

    for image in task["images"]:
        assert _original(settings, image["id"]).is_file()
        assert _cached(settings, image["id"]).is_file()
        assert client.get(image["url"]).status_code == 200


def test_clean_image_is_stored_as_a_row_with_the_metadata_it_was_generated_with(
    client: TestClient, fake_comfy: FakeComfyServer, settings: Settings
) -> None:
    """AC：通过审核的图 → 一行记录（元数据 + 任务号 + 序号），负向词只存用户可见的那份。"""

    task = _run_task(
        client,
        fake_comfy,
        mode="advanced",
        seed=123,
        steps=7,
        cfg=4.5,
        sampler_name="euler",
        scheduler="karras",
        denoise=0.9,
        width=512,
        height=768,
        negative_prompt="low quality",
    )
    image_id = task["images"][0]["id"]
    rows = _rows(client)

    assert len(rows) == 1
    row = rows[0]
    assert row["id"] == image_id
    assert row["owner_id"] == _me(client)["id"]
    assert row["task_id"] == task["task_id"]
    assert row["ordinal"] == 0
    assert row["model"] == "Anima_base-v1.0"  # 默认模型（清单里的 default_model）
    assert row["mode"] == "advanced"
    assert (row["steps"], row["cfg"], row["sampler"], row["scheduler"], row["denoise"]) == (
        7,
        4.5,
        "euler",
        "karras",
        0.9,
    )
    assert (row["seed"], row["width"], row["height"]) == (123, 512, 768)
    assert row["positive_prompt"] == "a cat reading a book in a library"
    # 强制负向词永不落库：库里只有用户写的那一份（ADR-0006 §8）。
    assert row["negative_prompt"] == "low quality"
    assert "nsfw" not in row["negative_prompt"]
    # AC：行、PNG 原件与 WEBP 展示图一次生成就都在。
    assert _original(settings, image_id).is_file()
    assert _cached(settings, image_id).is_file()


def test_blocked_image_has_no_row_no_file_and_no_id(
    client: TestClient, fake_comfy: FakeComfyServer, settings: Settings
) -> None:
    """AC：被拦的图不落库、不落盘，任务响应里 `id` 为 `null`。"""

    task = _run_task(client, fake_comfy, scenario=HIT_PARTIAL, count=4)

    assert task["status"] == "blocked"
    assert [image["ordinal"] for image in task["images"]] == [0, 1, 2, 3]
    assert [image["blocked"] for image in task["images"]] == [False, True, False, False]
    assert task["images"][1]["id"] is None
    assert task["images"][1]["download_url"] is None

    clean_ids = [image["id"] for image in task["images"] if not image["blocked"]]
    assert all(isinstance(image_id, int) for image_id in clean_ids)
    assert len(set(clean_ids)) == 3
    # 四张里只有三行；命中那张没有 id，也没有任何文件落盘。
    rows = _rows(client)
    assert [row["ordinal"] for row in rows] == [0, 2, 3]
    stored = sorted(path.name for path in (settings.data_dir / "images").glob("*.png"))
    assert stored == sorted(f"{image_id}.png" for image_id in clean_ids)
    # 展示图同样只给这三张：命中图没有 id，缓存里不会有它的副本。
    displays = sorted(path.name for path in (settings.data_dir / "cache").glob("*.webp"))
    assert displays == sorted(f"{image_id}.webp" for image_id in clean_ids)


def test_missing_original_is_gone_for_display_and_download(
    client: TestClient, fake_comfy: FakeComfyServer, settings: Settings
) -> None:
    """行还在但文件没了（本机清理 / 手工删除）→ 410，不是 404、也不是 500。"""

    task = _run_task(client, fake_comfy)
    image = task["images"][0]
    _original(settings, image["id"]).unlink()

    for suffix in ("", "/download"):
        response = client.get(image["url"] + suffix)
        assert response.status_code == 410, response.text
        assert response.json()["error"]["code"] == "E_IMAGE_GONE"
        assert response.json()["error"]["detail"] == {"image_id": image["id"]}


def test_other_users_image_is_not_found(
    client: TestClient, fake_comfy: FakeComfyServer, settings: Settings
) -> None:
    """AC：别人的图与不存在的图统一 404（防枚举，ADR-0006 §4）。"""

    task = _run_task(client, fake_comfy)
    image = task["images"][0]

    with make_client(settings, email="intruder@example.com") as other:
        for suffix in ("", "/download"):
            intruder = other.get(image["url"] + suffix)
            missing = other.get(f"/api/images/999999{suffix}")
            assert intruder.status_code == 404
            assert missing.status_code == 404
            assert intruder.json()["error"]["code"] == "E_NOT_FOUND"
            # 两种情形的回答同形（detail 里只是回显请求的 id，不透露这张图是否存在）。
            assert intruder.json()["error"]["message"] == missing.json()["error"]["message"]
            assert intruder.json()["error"]["detail"].keys() == {"image_id"}
        # 别人的任务号同样看不见：与不存在的任务号同一种回答。
        assert other.get(f"/api/tasks/{task['task_id']}").status_code == 400


def test_image_endpoints_require_login(
    anon_client: TestClient, fake_comfy: FakeComfyServer
) -> None:
    """取图从 v0.2 起要登录（ADR-0006 §4）；未登录是 401，不是 404。"""

    for suffix in ("", "/download"):
        response = anon_client.get(f"/api/images/1{suffix}")
        assert response.status_code == 401, response.text
        assert response.json()["error"]["code"] == "E_AUTH_REQUIRED"


def test_original_removed_mid_transcode_is_gone_not_an_internal_error(
    client: TestClient,
    fake_comfy: FakeComfyServer,
    settings: Settings,
    monkeypatch: Any,
) -> None:
    """清理/删除在"判断还活着"与"打开文件"之间删掉原件时，仍然只能报 410。

    这条守住 AGENTS §5 的"不许裸抛 500"：真实竞态窗口很小，只能靠注入复现。
    """

    task = _run_task(client, fake_comfy)
    image = task["images"][0]
    # 预热过的展示图先删掉：只有在需要重建缓存时才会碰原件，竞态窗口也在这里。
    _cached(settings, image["id"]).unlink()
    real = images_module._transcode_to_webp

    def vanish_then_transcode(png: Path, dest: Path) -> None:
        png.unlink()
        real(png, dest)

    monkeypatch.setattr(images_module, "_transcode_to_webp", vanish_then_transcode)

    response = client.get(image["url"])
    assert response.status_code == 410, response.text
    assert response.json()["error"]["code"] == "E_IMAGE_GONE"


def test_transcode_failure_is_comfy_down(
    client: TestClient, fake_comfy: FakeComfyServer, settings: Settings, monkeypatch: Any
) -> None:
    """本机转码失败（坏文件 / IO 错误）→ 503 E_COMFY_DOWN（八码里没有内部错误，ADR-0004）。"""

    task = _run_task(client, fake_comfy)
    # 展示图在落库时预热过；删掉缓存才会触发转码（失败路径正是它）。
    _cached(settings, task["images"][0]["id"]).unlink()

    def boom(_png: Path, _dest: Path) -> None:
        raise OSError("disk on fire")

    monkeypatch.setattr(images_module, "_transcode_to_webp", boom)

    response = client.get(task["images"][0]["url"])
    assert response.status_code == 503, response.text
    assert response.json()["error"]["code"] == "E_COMFY_DOWN"
    assert "disk on fire" not in response.text


def test_download_is_the_png_original_named_after_the_image_id(
    client: TestClient, fake_comfy: FakeComfyServer, settings: Settings
) -> None:
    task = _run_task(client, fake_comfy)
    image = task["images"][0]
    response = client.get(image["url"] + "/download")

    assert response.status_code == 200
    assert response.headers["content-type"] == "image/png"
    assert response.content == _original(settings, image["id"]).read_bytes()
    assert response.content.startswith(b"\x89PNG")
    assert "attachment" in response.headers["content-disposition"]
    assert f'drawrtai-{image["id"]}.png' in response.headers["content-disposition"]


def test_a_failed_batch_writes_no_rows_and_no_files(
    client: TestClient, fake_comfy: FakeComfyServer, settings: Settings
) -> None:
    """判定拿不到就一张都不放行（ADR-0002）：行与文件都不能留下。"""

    fake_comfy.fake.reset(VERDICT_MISSING)
    submitted = client.post("/api/generate", json={"prompt": "a cat", "count": 2})
    assert submitted.status_code == 202, submitted.text
    task = wait_for_terminal(client, submitted.json()["task_id"])

    assert task["status"] == "failed"
    assert _rows(client) == []
    assert list((settings.data_dir / "images").glob("*.png")) == []
    assert list((settings.data_dir / "cache").glob("*.webp")) == []
"""#4 展示图与下载图：WEBP 懒转码 + 缓存、TTL 过期、后台清理。

全部在 HTTP 接缝上测（前端拿到的字节），另外直接调 `ImageStore.sweep()` 测清理，
因为「后台线程真的跑了」只能靠轮询时间窗，属于不稳定的断言。
"""

from __future__ import annotations

import os
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from PIL import Image

from app.core.config import Settings
from app.main import create_app
from app.services import images as images_module
from tests.fake_comfy import SUCCESS, FakeComfyServer
from tests.helpers import wait_for_terminal


def _run_task(
    client: TestClient, fake_comfy: FakeComfyServer, count: int = 1
) -> dict[str, Any]:
    fake_comfy.fake.reset(SUCCESS)
    response = client.post(
        "/api/generate", json={"prompt": "a cat reading a book in a library", "count": count}
    )
    assert response.status_code == 202, response.text
    task = wait_for_terminal(client, response.json()["task_id"])
    assert task["status"] == "completed", task
    return task


def _original(settings: Settings, task: dict[str, Any], index: int = 0) -> Path:
    return settings.data_dir / "images" / task["task_id"] / f"{index:02d}.png"


def _cached(settings: Settings, task: dict[str, Any], index: int = 0) -> Path:
    return settings.data_dir / "cache" / task["task_id"] / f"{index:02d}.webp"


def test_display_image_is_webp_and_leaves_the_png_original_alone(
    client: TestClient, fake_comfy: FakeComfyServer, settings: Settings
) -> None:
    task = _run_task(client, fake_comfy)
    original = _original(settings, task)
    before = original.read_bytes()

    response = client.get(task["images"][0]["url"])

    assert response.status_code == 200
    assert response.headers["content-type"] == "image/webp"
    assert response.content[:4] == b"RIFF"
    assert response.content[8:12] == b"WEBP"
    # 展示图是从原件派生的：`var/images/` 里必须还是 ComfyUI 给的那个 PNG。
    assert original.read_bytes() == before
    assert original.read_bytes().startswith(b"\x89PNG")

    cached = _cached(settings, task)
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
    transcodes: list[Path] = []
    real = images_module._transcode_to_webp

    def spy(png: Path, dest: Path) -> None:
        transcodes.append(png)
        real(png, dest)

    monkeypatch.setattr(images_module, "_transcode_to_webp", spy)

    first = client.get(task["images"][0]["url"])
    webp = _cached(settings, task)
    stamp = webp.stat().st_mtime_ns
    second = client.get(task["images"][0]["url"])

    assert transcodes == [_original(settings, task)]
    assert second.content == first.content
    assert webp.stat().st_mtime_ns == stamp  # 第二次没有重写缓存


def test_display_is_transcoded_per_image_and_only_when_asked(
    client: TestClient, fake_comfy: FakeComfyServer, settings: Settings
) -> None:
    task = _run_task(client, fake_comfy, count=3)

    assert client.get(task["images"][1]["url"]).status_code == 200

    assert _cached(settings, task, 1).is_file()
    assert not _cached(settings, task, 0).exists()
    assert not _cached(settings, task, 2).exists()


def _age(path: Path, minutes: float) -> None:
    """把文件时间戳往前推，用来模拟「已经等了这么多分钟」。"""

    stamp = time.time() - minutes * 60
    os.utime(path, (stamp, stamp))


def test_expired_image_is_gone_for_display_and_download(
    client: TestClient, fake_comfy: FakeComfyServer, settings: Settings
) -> None:
    task = _run_task(client, fake_comfy)
    _age(_original(settings, task), settings.img_ttl_min + 1)

    for suffix in ("", "/download"):
        response = client.get(task["images"][0]["url"] + suffix)
        assert response.status_code == 410, response.text
        assert response.json()["error"]["code"] == "E_IMAGE_GONE"
        assert response.json()["error"]["detail"] == {
            "task_id": task["task_id"],
            "index": 0,
        }


def test_image_inside_the_ttl_is_still_delivered(
    client: TestClient, fake_comfy: FakeComfyServer, settings: Settings
) -> None:
    """TTL 是「到点才失效」：差一分钟仍然给图，别把孩子和洗澡水一起倒掉。"""

    task = _run_task(client, fake_comfy)
    _age(_original(settings, task), settings.img_ttl_min - 1)

    assert client.get(task["images"][0]["url"]).status_code == 200
    assert client.get(task["images"][0]["url"] + "/download").status_code == 200


def test_expiry_wins_over_an_existing_display_cache(
    client: TestClient, fake_comfy: FakeComfyServer, settings: Settings
) -> None:
    """先看过图（缓存已生成），TTL 到期后仍然只能 410：缓存不能给过期图续命。"""

    task = _run_task(client, fake_comfy)
    assert client.get(task["images"][0]["url"]).status_code == 200
    assert _cached(settings, task).is_file()

    _age(_original(settings, task), settings.img_ttl_min + 1)

    response = client.get(task["images"][0]["url"])
    assert response.status_code == 410
    assert response.json()["error"]["code"] == "E_IMAGE_GONE"
    # 缓存文件还在盘上，但取图入口已经不给：判过期的是原件，不是缓存。
    assert _cached(settings, task).is_file()


def test_original_removed_mid_transcode_is_gone_not_an_internal_error(
    client: TestClient,
    fake_comfy: FakeComfyServer,
    settings: Settings,
    monkeypatch: Any,
) -> None:
    """清理线程在"判断还活着"与"打开文件"之间删掉原件时，仍然只能报 410。

    这条守住 AGENTS §5 的"不许裸抛 500"：真实竞态窗口很小，只能靠注入复现。
    """

    task = _run_task(client, fake_comfy)
    real = images_module._transcode_to_webp

    def vanish_then_transcode(png: Path, dest: Path) -> None:
        png.unlink()
        real(png, dest)

    monkeypatch.setattr(images_module, "_transcode_to_webp", vanish_then_transcode)

    response = client.get(task["images"][0]["url"])
    assert response.status_code == 410, response.text
    assert response.json()["error"]["code"] == "E_IMAGE_GONE"


def test_sweep_removes_the_expired_image_and_its_display_copy(
    client: TestClient, fake_comfy: FakeComfyServer, settings: Settings
) -> None:
    expired = _run_task(client, fake_comfy)
    fresh = _run_task(client, fake_comfy)
    assert client.get(expired["images"][0]["url"]).status_code == 200  # 先造出展示图缓存
    assert client.get(fresh["images"][0]["url"]).status_code == 200

    _age(_original(settings, expired), settings.img_ttl_min + 1)
    removed = client.app.state.runtime.images.sweep()

    # 原件 + 它的展示图，两张都要走；缓存比原件活得久就等于违规像素之外又多一份垃圾。
    assert removed == 2
    assert not _original(settings, expired).exists()
    assert not _cached(settings, expired).exists()
    assert not _original(settings, expired).parent.exists()

    assert _original(settings, fresh).is_file()
    assert _cached(settings, fresh).is_file()
    assert client.get(fresh["images"][0]["url"]).status_code == 200


def test_swept_image_is_gone_rather_than_unknown(
    client: TestClient, fake_comfy: FakeComfyServer, settings: Settings
) -> None:
    """清理之后接口必须说 E_IMAGE_GONE：400 会让前端以为「这张图从来没存在过」。"""

    task = _run_task(client, fake_comfy)
    _age(_original(settings, task), settings.img_ttl_min + 1)
    client.app.state.runtime.images.sweep()

    for suffix in ("", "/download"):
        response = client.get(task["images"][0]["url"] + suffix)
        assert response.status_code == 410, response.text
        assert response.json()["error"]["code"] == "E_IMAGE_GONE"


def test_image_file_removed_outside_the_api_is_gone_not_a_bad_request(
    client: TestClient, fake_comfy: FakeComfyServer, settings: Settings
) -> None:
    task = _run_task(client, fake_comfy)
    _original(settings, task).unlink()

    for suffix in ("", "/download"):
        response = client.get(task["images"][0]["url"] + suffix)
        assert response.status_code == 410, response.text
        assert response.json()["error"]["code"] == "E_IMAGE_GONE"


def test_background_sweeper_deletes_expired_files_on_its_own(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """AC 要的是「后台清理」：不调 sweep()，等线程自己动手。"""

    fast_gc = replace(settings, image_cleanup_interval_s=0.05)
    with TestClient(create_app(fast_gc)) as client:
        task = _run_task(client, fake_comfy)
        original = _original(fast_gc, task)
        _age(original, fast_gc.img_ttl_min + 1)

        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and original.exists():
            time.sleep(0.02)

        assert not original.exists(), "后台清理线程没有按 TTL 删掉过期图片"
        assert client.get(task["images"][0]["url"]).status_code == 410
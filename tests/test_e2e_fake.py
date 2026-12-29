"""用假服务跑通「提交 → 轮询 → 取图」，全程不碰真机。"""

from __future__ import annotations

import time
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings
from tests.fake_comfy import (
    HIT,
    HIT_PARTIAL,
    HTTP_500,
    SUCCESS,
    TIMEOUT,
    VERDICT_MISSING,
    FakeComfyServer,
)
from tests.helpers import image_rows, make_client
from tests.helpers import wait_for_terminal as _wait_for_terminal


def _submit(client: TestClient, **payload: Any) -> dict[str, Any]:
    body: dict[str, Any] = {"prompt": "a cat reading a book in a library"}
    body.update(payload)
    response = client.post("/api/generate", json=body)
    assert response.status_code == 202, response.text
    submitted = response.json()
    # worker 可能已经抢到任务，提交响应的状态是"当前状态"而不是快照。
    assert submitted["status"] in {"queued", "generating"}, submitted
    assert submitted["task_id"]
    assert submitted["queue_position"] == 0
    return submitted


def test_submit_poll_and_fetch_image(
    client: TestClient, fake_comfy: FakeComfyServer, settings: Settings
) -> None:
    fake_comfy.fake.reset(SUCCESS)
    submitted = _submit(client)
    task = _wait_for_terminal(client, submitted["task_id"])

    assert task["status"] == "completed"
    assert task["error"] is None
    assert len(task["images"]) == 1
    image = task["images"][0]
    assert isinstance(image["id"], int)
    # 未命中时 PNG 真的按图片 id 落盘（AC：未命中 → PNG 落盘）。
    assert _stored_files(settings) == [f"{image['id']}.png"]
    assert len(fake_comfy.fake.views) == 1

    display = client.get(image["url"])
    assert display.status_code == 200
    # #4：网格里显示的是转码后的 WEBP，原件 PNG 只走下载口。
    assert display.headers["content-type"] == "image/webp"
    assert display.content[:4] == b"RIFF"
    assert display.content[8:12] == b"WEBP"

    download = client.get(image["download_url"])
    assert download.status_code == 200
    assert download.headers["content-type"] == "image/png"
    assert download.content.startswith(b"\x89PNG")  # 下载的是 ComfyUI 给的 PNG 原件
    assert download.content == (settings.data_dir / "images" / f"{image['id']}.png").read_bytes()
    assert "attachment" in download.headers["content-disposition"]
    assert f'drawrtai-{image["id"]}.png' in download.headers["content-disposition"]

    # 假服务收到的正是这次请求：提示词进到了模板，filename_prefix 带任务号。
    sent = fake_comfy.fake.requests
    assert len(sent) == 1
    workflow = sent[0]["prompt"]
    texts = [
        node["inputs"].get("text")
        for node in workflow.values()
        if node.get("class_type") == "CLIPTextEncode"
    ]
    # 默认是普通模式：用户那句话经云端改写后进模板（假 LLM 把原句回显在 positive 里）。
    assert any("a cat reading a book in a library" in text for text in texts), texts
    prefixes = [
        node["inputs"].get("filename_prefix")
        for node in workflow.values()
        if str(node.get("class_type", "")).startswith("SaveImage")
    ]
    assert prefixes == [f"drawrtai_{submitted['task_id']}"]


def test_count_uses_one_batch_call(client: TestClient, fake_comfy: FakeComfyServer) -> None:
    """AC：1–4 张走一次 batch，而不是循环提交四次。"""

    fake_comfy.fake.reset(SUCCESS)
    submitted = _submit(client, count=4)
    task = _wait_for_terminal(client, submitted["task_id"])

    assert task["status"] == "completed"
    assert [image["ordinal"] for image in task["images"]] == [0, 1, 2, 3]
    assert len({image["id"] for image in task["images"]}) == 4
    # 一次提交 = 一次 ComfyUI 调用；图数进的是 EmptyLatentImage.batch_size。
    assert len(fake_comfy.fake.requests) == 1
    workflow = fake_comfy.fake.requests[0]["prompt"]
    latent = next(
        node
        for node in workflow.values()
        if isinstance(node, dict) and node.get("class_type") == "EmptyLatentImage"
    )
    assert latent["inputs"]["batch_size"] == 4

    # 网格里每张图各自可取、各自可下载，不共用同一个地址。
    for image in task["images"]:
        assert client.get(image["url"]).status_code == 200
        assert client.get(image["download_url"]).status_code == 200


def test_comfy_5xx_fails_the_task_with_comfy_down(
    client: TestClient, fake_comfy: FakeComfyServer
) -> None:
    fake_comfy.fake.reset(HTTP_500)
    submitted = _submit(client, prompt="anything benign")
    task = _wait_for_terminal(client, submitted["task_id"])

    assert task["status"] == "failed"
    assert task["error"]["code"] == "E_COMFY_DOWN"
    assert client.get("/api/errors").status_code == 200


def test_comfy_timeout_fails_the_task(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    fast_timeout = replace(settings, comfy_poll_timeout_s=1.0, poll_interval_s=0.02)
    with make_client(fast_timeout) as client:
        fake_comfy.fake.reset(TIMEOUT)
        submitted = _submit(client, prompt="slow one")
        # AC：状态能从 queued → generating 被轮询到（timeout 剧本会一直停在 generating）。
        running = _wait_for_status(client, submitted["task_id"], "generating")
        assert running["queue_position"] == 0
        task = _wait_for_terminal(client, submitted["task_id"])

    assert task["status"] == "failed"
    assert task["error"]["code"] == "E_COMFY_DOWN"


def test_invalid_payload_is_a_bad_request(client: TestClient) -> None:
    response = client.post("/api/generate", json={"prompt": ""})
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "E_BAD_REQUEST"

    unknown_field = client.post("/api/generate", json={"prompt": "x", "surprise": 1})
    assert unknown_field.status_code == 400
    assert unknown_field.json()["error"]["code"] == "E_BAD_REQUEST"


@pytest.mark.parametrize("count", [0, 5, -1, 2.5])
def test_count_out_of_range_is_a_bad_request(client: TestClient, count: float) -> None:
    """AC：图数只收 1–4，越界是入参错误而不是 500，也不该建任务。"""

    response = client.post("/api/generate", json={"prompt": "a cat", "count": count})
    assert response.status_code == 400, response.text
    assert response.json()["error"]["code"] == "E_BAD_REQUEST"
    assert client.get("/api/queue").json() == {"waiting": 0, "running": False}


def test_unknown_task_and_image_are_not_found(client: TestClient) -> None:
    missing_task = client.get("/api/tasks/does-not-exist")
    assert missing_task.status_code == 400
    assert missing_task.json()["error"]["code"] == "E_BAD_REQUEST"

    # #48：取图按图片 id，不存在的 id 统一 404（不区分"没有这张图"与"不是你的"）。
    missing_image = client.get("/api/images/999999")
    assert missing_image.status_code == 404
    assert missing_image.json()["error"]["code"] == "E_NOT_FOUND"

    # v0.1 的两条「任务号 + 序号」取图路由已经删除：它们不再有业务响应，只剩静态挂载的 404。
    submitted = _submit(client)
    task_id = submitted["task_id"]
    _wait_for_terminal(client, task_id)
    for suffix in ("", "/download"):
        legacy = client.get(f"/api/tasks/{task_id}/images/0{suffix}")
        assert legacy.status_code == 404
        assert '"code"' not in legacy.text


def test_queue_and_task_queries_require_login(anon_client: TestClient) -> None:
    """#48 / ADR-0006 §4：队列、任务查询与取图一起收进登录校验。"""

    for path in ("/api/queue", "/api/tasks/whatever"):
        response = anon_client.get(path)
        assert response.status_code == 401, response.text
        assert response.json()["error"]["code"] == "E_AUTH_REQUIRED"


def test_queue_overview_returns_to_idle(client: TestClient, fake_comfy: FakeComfyServer) -> None:
    fake_comfy.fake.reset(SUCCESS)
    submitted = _submit(client)
    _wait_for_terminal(client, submitted["task_id"])

    queue = client.get("/api/queue")
    assert queue.status_code == 200
    assert queue.json() == {"waiting": 0, "running": False}


def _stored_files(settings: Settings) -> list[str]:
    """`var/images/` 下所有 PNG 的文件名（#48 起按图片 id 平铺，没有任务目录）。"""

    directory = settings.data_dir / "images"
    return sorted(path.name for path in directory.glob("*.png")) if directory.is_dir() else []


def _wait_for_status(
    client: TestClient, task_id: str, status: str, timeout: float = 10.0
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        payload = client.get(f"/api/tasks/{task_id}").json()
        if payload["status"] == status:
            return payload
        time.sleep(0.02)
    raise AssertionError(f"任务 {task_id} 在 {timeout}s 内没有进入 {status}")


def test_hit_marks_the_task_blocked_and_swaps_in_the_placeholder(
    client: TestClient, fake_comfy: FakeComfyServer
) -> None:
    """L2 命中：任务标记拦截，展示位换成 CENSORED 占位图，下载地址消失。"""

    fake_comfy.fake.reset(HIT)
    submitted = _submit(client, count=2)
    task = _wait_for_terminal(client, submitted["task_id"])

    assert task["status"] == "blocked"
    assert task["error"] is None
    assert [image["ordinal"] for image in task["images"]] == [0, 1]
    assert [image["blocked"] for image in task["images"]] == [True, True]
    for image in task["images"]:
        assert image["id"] is None  # 没有行，也就没有 id
        assert image["url"] == "/censored.jpg"
        assert image["download_url"] is None

    placeholder = client.get("/censored.jpg")
    assert placeholder.status_code == 200
    assert placeholder.headers["content-type"] == "image/jpeg"
    assert placeholder.content.startswith(b"\xff\xd8")  # JPEG 魔数

    # 判定来自 verdict 而不是像素：命中的图一次都没被取回（/view 没被调用）。
    assert fake_comfy.fake.views == []


def test_blocked_image_is_never_deliverable(
    client: TestClient, fake_comfy: FakeComfyServer, settings: Settings
) -> None:
    """§6：命中审核的图既拿不到原图，也不留在 `var/` 与库里（#14、#15、#48）。"""

    fake_comfy.fake.reset(HIT)
    submitted = _submit(client)
    task = _wait_for_terminal(client, submitted["task_id"])
    task_id = submitted["task_id"]

    image = task["images"][0]
    assert image["id"] is None
    for suffix in ("", "/download"):
        # 没有 id 就没有可取回的地址；拿任务号拼旧路由同样取不到（路由已删）。
        assert client.get(f"/api/tasks/{task_id}/images/0{suffix}").status_code == 404

    # 判定命中后一步都不下载：磁盘上没有任何文件，库里也没有行。
    assert _stored_files(settings) == []
    # 展示图缓存同样不许出现（§6 的红线要盯住两个目录，不只是 var/images）。
    assert not (settings.data_dir / "cache").exists()
    assert image_rows(client) == []


def test_partial_hit_delivers_the_clean_images_of_the_same_batch(
    client: TestClient, fake_comfy: FakeComfyServer, settings: Settings
) -> None:
    """L2 是逐张判定：同批次里没命中的图照常交付，命中的那张才换成占位图。"""

    fake_comfy.fake.reset(HIT_PARTIAL)
    submitted = _submit(client, count=4)
    task = _wait_for_terminal(client, submitted["task_id"])

    assert task["status"] == "blocked"
    assert [image["ordinal"] for image in task["images"]] == [0, 1, 2, 3]
    assert [image["blocked"] for image in task["images"]] == [False, True, False, False]

    clean_images = [image for image in task["images"] if not image["blocked"]]
    hit_image = task["images"][1]
    ids = [image["id"] for image in clean_images]
    # AC：一次 4 张、其中 1 张被拦 → 每张都能对上一个确定的 id（被拦为 null）。
    assert all(isinstance(image_id, int) for image_id in ids)
    assert len(set(ids)) == 3
    assert hit_image["id"] is None
    for image in clean_images:
        assert image["url"] == f"/api/images/{image['id']}"
        assert image["download_url"] == f"{image['url']}/download"
        assert client.get(image["url"]).status_code == 200
        assert client.get(image["download_url"]).status_code == 200

    assert hit_image["url"] == "/censored.jpg"
    assert hit_image["download_url"] is None

    # 四张里只落三张干净图，文件名就是各自 id；命中那张一次都不许取回（#20）。
    assert _stored_files(settings) == sorted(f"{image_id}.png" for image_id in ids)
    assert len(fake_comfy.fake.views) == 3, fake_comfy.fake.views
    assert all(name.endswith("_clean.png") for name in fake_comfy.fake.views)
    assert [name.rsplit("_", 2)[-2] for name in fake_comfy.fake.views] == ["00", "02", "03"]


def test_missing_verdict_fails_the_task_with_review_down(
    client: TestClient, fake_comfy: FakeComfyServer, settings: Settings
) -> None:
    """拿不到 verdict 就 fail-closed：不放行、不落盘（ADR-0002 决定 6）。"""

    fake_comfy.fake.reset(VERDICT_MISSING)
    submitted = _submit(client)
    task = _wait_for_terminal(client, submitted["task_id"])

    assert task["status"] == "failed"
    assert task["error"]["code"] == "E_REVIEW_DOWN"
    assert task["images"] == []
    assert _stored_files(settings) == []


def test_unreachable_comfy_fails_the_task_with_comfy_down(
    settings: Settings, unused_port: int
) -> None:
    """ComfyUI 不可达是稳定错误码，不是 500。"""

    unreachable = replace(
        settings,
        comfy_base_url=f"http://127.0.0.1:{unused_port}",
        comfy_request_timeout_s=2.0,
    )
    with make_client(unreachable) as client:
        submitted = _submit(client, prompt="a quiet lake at dawn")
        task = _wait_for_terminal(client, submitted["task_id"])

    assert task["status"] == "failed"
    assert task["error"]["code"] == "E_COMFY_DOWN"
    assert task["images"] == []


def test_health_uses_the_same_fake_service(client: TestClient) -> None:
    health = client.get("/api/health").json()
    assert health["comfy"]["reachable"] is True


def test_home_page_is_the_site_entry_shell(client: TestClient) -> None:
    """#76：`/` 是入口壳——两个主入口 + 简介；文生图表单仍在 `/index.html`。"""

    home = client.get("/")
    assert home.status_code == 200
    assert '<header id="site-nav"></header>' in home.text
    assert 'href="/index.html"' in home.text
    assert 'href="/gallery.html"' in home.text
    assert "开始创作" in home.text
    assert "进入画廊" in home.text
    # 首页不再是文生图表单：表单与结果区不在这里，行为不搬家。
    assert 'id="generate-form"' not in home.text
    assert 'id="prompt"' not in home.text
    assert 'id="results"' not in home.text

    generate = client.get("/index.html")
    assert generate.status_code == 200
    assert 'id="generate-form"' in generate.text
    assert 'id="results"' in generate.text


@pytest.mark.parametrize("query", ["task=abc123", "reuse=7", "reuse_work=3", "task=abc&reuse=7"])
def test_legacy_generate_deep_links_redirect_to_the_generate_page(
    client: TestClient, query: str
) -> None:
    """#76：拆页前分享的 `/?task=` 等深链接仍能回到文生图页，而不是被首页吞掉。"""

    response = client.get("/?" + query, follow_redirects=False)
    assert response.status_code == 307
    assert response.headers["location"] == "/index.html?" + query


@pytest.mark.parametrize(
    "path", ["/", "/index.html", "/gallery.html", "/space.html", "/lexicon.html", "/admin.html"]
)
def test_every_nav_target_is_served(client: TestClient, path: str) -> None:
    """#76 / #108 AC：六项导航没有死链，深链接与刷新都能直接打开对应页面。"""

    response = client.get(path)
    assert response.status_code == 200, path
    assert response.headers["content-type"].startswith("text/html"), path


def test_generate_page_wires_the_result_renderer(client: TestClient) -> None:
    """#2 / #14：文生图页把渲染交给 `/js/results.js`，自己绝不拼取图地址。

    真正「渲染出来的 src 对不对」由 `tests/test_static_js.py` 用 node 执行那个模块来断言
    （#20：只 grep 源码的用例改坏了也不会红）。
    """

    page = client.get("/index.html")
    assert page.status_code == 200
    assert 'id="prompt"' in page.text
    assert 'id="model"' in page.text  # #3：模型选择器由 /api/models 填充
    assert 'id="resolution"' in page.text  # 分辨率随模型类型切换
    assert "fetch('/api/models'" in page.text
    assert 'id="results"' in page.text
    assert "submitGeneration" in page.text  # 提交统一走 api.js（#47），页面不自己拼 fetch
    assert "fetch('/api/tasks/'" in page.text
    assert "/js/results.js" in page.text  # 渲染逻辑在可测模块里
    assert 'type="module"' in page.text  # 少了它 import 就是 SyntaxError，整页 JS 全死
    # 调用必须真的在跑：`// renderImages(task, resultsEl);` 这种注释掉的行里同样含这串字符，
    # 所以只在"行首"匹配，排除被注释/被绕开的版本。
    calls = [
        line.strip()
        for line in page.text.splitlines()
        if line.strip().startswith("renderImages(")
    ]
    # #52 起渲染还接一个详情入口；真正渲染出来的内容仍由 test_static_js.py 断言。
    assert calls == ["renderImages(task, resultsEl, document, {"], calls
    assert "onDetail:" in page.text  # 每张有 id 的图都能打开详情弹窗
    assert "img.src" not in page.text  # 不许把渲染再内联回页面
    assert "/images/" not in page.text  # 自己拼 /images/N 就会在命中时 422 破图
    assert "CENSORED" in page.text

    # 模块必须真的取得到（404 等于页面静默报废，而页面测试仍会绿）。
    # "取到的 MIME 是不是合法 JS"由 tests/test_static_mime.py 单独守（#26）。
    script = client.get("/js/results.js")
    assert script.status_code == 200
    assert "renderImages" in script.text


def test_generate_page_lets_the_user_pick_a_batch_size(client: TestClient) -> None:
    """#9：图数 1–4 由页面选择并进请求体；默认 1，不在页面里循环提交四次。"""

    page = client.get("/index.html")
    assert page.status_code == 200
    assert 'id="count"' in page.text
    assert 'name="count"' in page.text
    for value in ("1", "2", "3", "4"):
        assert f'<option value="{value}"' in page.text, value
    assert "document.getElementById('count')" in page.text

    # 图数进提交体：页面把选择值交给 /js/form.js（#5），不再自己拼 body。
    assert "count: countEl.value" in page.text
    assert "body.count =" not in page.text
    # 一次请求一个任务：页面只有一个提交点，不许自己循环提交（AC：一次 batch 出完）。
    # 提交本身走 api.js 的 submitGeneration（#47），页面里只允许一处调用。
    assert page.text.count("await submitGeneration(") == 1
    api_js = (
        Path(__file__).resolve().parents[1] / "static" / "js" / "api.js"
    ).read_text(encoding="utf-8")
    assert api_js.count("'/api/generate'") == 1
    # 结果区是网格：1–4 张逐格排开，而不是挤在一条不换行的横条里。
    # #70 起样式只有 theme.css 一份，页面只 link 它；所以这里按页面实际取到的那份样式断言。
    assert '<link rel="stylesheet" href="/theme.css">' in page.text
    theme = client.get("/theme.css")
    assert theme.status_code == 200
    assert "#results" in theme.text
    # 断言必须落在 #results 这条规则里：分开 grep 全文件的话，规则丢了也照样绿。
    results_rule = theme.text.split("#results", 1)[1].split("}", 1)[0]
    assert "display: grid" in results_rule
    assert "grid-template-columns" in results_rule


def test_generate_page_shows_queue_position_and_estimate(client: TestClient) -> None:
    """#8：排队文案由 `/js/queue.js` 生成，页面不自己拼「前方 N 个任务」。"""

    page = client.get("/index.html")
    assert page.status_code == 200
    assert "/js/queue.js" in page.text
    calls = [
        line.strip()
        for line in page.text.splitlines()
        if line.strip().startswith("statusEl.textContent = formatTaskStatus(")
    ]
    assert calls == ["statusEl.textContent = formatTaskStatus(task);"], calls
    assert "'前方 ' +" not in page.text  # 文案不许再内联回页面

    script = client.get("/js/queue.js")
    assert script.status_code == 200
    assert "formatTaskStatus" in script.text

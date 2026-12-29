"""静态资源的响应头契约：JS 模块的 MIME（#26）与静态前端的缓存口径（#96）。

为什么单开一个文件：`.js` 的 content-type 由 `Starlette.FileResponse` 调 `mimetypes.guess_type()`
决定，而 Python **在 Windows 上读注册表**——同一份文件在 Linux/CI 上是 `text/javascript`，
在某些 Windows 机器上是 `application/javascript`。两者都是合法的 JS MIME（RFC 9239 + 历史遗留），
所以这不是服务端 bug，而是"测试写死了其中一个值"的可移植性问题。

这里守住三条：
1. 两种合法值都认——但**只认这两种**，放宽成"任意 content-type"等于放走 `text/plain`；
2. 用猴子补丁把注册表那一半模拟出来。不模拟的话，这个失败在 Linux/CI 上永远看不见；
3. 静态前端（页面 / 模块 / 样式）一律 `Cache-Control: no-cache`（#96）：部署后浏览器不会再
   拿旧的 `/js/api.js` 配新的 `space.html`——那种半旧模块图会让整页脚本因缺少具名导出而白屏。
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from tests.helpers import assert_javascript_content_type

# 页面真正会去 fetch 的模块；v0.2 的主页与用户空间都用 ESM，MIME 错了整页白屏（#26、#47）。
JS_MODULES = (
    "/js/results.js",
    "/js/queue.js",
    "/js/api.js",
    "/js/auth.js",
    "/js/nav.js",
    "/js/lexicon.js",
)


@pytest.mark.parametrize("path", JS_MODULES)
def test_js_module_is_served_with_a_legal_javascript_mime(
    client: TestClient, path: str
) -> None:
    response = client.get(path)

    assert response.status_code == 200
    assert_javascript_content_type(response.headers["content-type"], label=path)


@pytest.mark.parametrize("path", JS_MODULES)
def test_js_module_mime_survives_the_windows_registry_value(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    """模拟注册表把 `.js` 映射成 `application/javascript` 的 Windows 机器（#26 的现场）。"""

    import starlette.responses as starlette_responses

    monkeypatch.setattr(
        starlette_responses,
        "guess_type",
        lambda url, strict=True: ("application/javascript", None),
    )

    response = client.get(path)

    # 先证明补丁真的生效：哪天 Starlette 换了解析 MIME 的地方，补丁会静默失效，
    # 而这条用例会继续在 Linux 上变绿——正好复现 #26 的盲区。失效就要跟着改这里。
    assert response.headers["content-type"].split(";")[0] == "application/javascript", (
        "模拟没生效：Starlette 换了解析 MIME 的地方，这条用例需要跟着改（#26）"
    )
    assert_javascript_content_type(response.headers["content-type"], label=path)


def test_js_mime_check_accepts_only_the_two_legal_types() -> None:
    """白名单的"另一头"也要守住：别为了跨平台把它放宽成任意 content-type。"""

    for good in ("text/javascript", "application/javascript", "text/javascript; charset=utf-8"):
        assert_javascript_content_type(good)

    for bad in ("text/plain", "application/octet-stream", ""):
        with pytest.raises(AssertionError):
            assert_javascript_content_type(bad)


CACHE_REVALIDATED_PATHS = (
    "/js/api.js",
    "/js/auth.js",  # 页面 import 的具名导出就在这类模块里
    "/index.html",
    "/lexicon.html",
    "/space.html",
    "/js/lexicon.js",
    "/theme.css",
    "/",
)


@pytest.mark.parametrize("path", CACHE_REVALIDATED_PATHS)
def test_static_frontend_revalidates_so_a_deploy_is_never_half_old(
    client: TestClient, path: str
) -> None:
    """#96：静态前端一律 `Cache-Control: no-cache`，发版后不会再出现"HTML 新、JS 旧"。

    现场是 `space.html` 报 `does not provide an export named 'deleteAccount'`：页面是新的、
    `/js/api.js` 是浏览器缓存的旧版。`no-cache` **不是"不缓存"**——文件没变时仍走 304，
    可省的流量照省；只是每次用之前回源校验一次，模块图（HTML → JS）不会跨版本混用。
    """

    response = client.get(path)

    assert response.status_code == 200, path
    cache_control = response.headers.get("cache-control", "")
    assert "no-cache" in cache_control, f"{path}: {cache_control!r}"

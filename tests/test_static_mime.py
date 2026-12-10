"""静态 JS 模块的 MIME 契约（#26）。

为什么单开一个文件：`.js` 的 content-type 由 `Starlette.FileResponse` 调 `mimetypes.guess_type()`
决定，而 Python **在 Windows 上读注册表**——同一份文件在 Linux/CI 上是 `text/javascript`，
在某些 Windows 机器上是 `application/javascript`。两者都是合法的 JS MIME（RFC 9239 + 历史遗留），
所以这不是服务端 bug，而是"测试写死了其中一个值"的可移植性问题。

这里守住两条：
1. 两种合法值都认——但**只认这两种**，放宽成"任意 content-type"等于放走 `text/plain`；
2. 用猴子补丁把注册表那一半模拟出来。不模拟的话，这个失败在 Linux/CI 上永远看不见。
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
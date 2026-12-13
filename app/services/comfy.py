"""ComfyUI HTTP 客户端：只与一个实例对话，地址由配置注入（ADR-0001）。

这一层只做协议翻译：把 httpx 的异常收敛成 `ComfyFailure`，让上层能给出稳定的错误码。

v0.3 起多一个方向：`upload_image` 把图片**推给** ComfyUI（超分需要源图在它的 input 目录里，
ADR-0008 决定 1）；出图仍然是"ComfyUI 把图推给后端"。
"""

from __future__ import annotations

import hashlib
import time
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal
from urllib.parse import quote

import httpx

ComfyFailureKind = Literal["unreachable", "timeout", "http", "bad_response"]


class ComfyFailure(Exception):
    """ComfyUI 不可用 / 超时 / 返回不可解析时的统一异常。"""

    def __init__(self, kind: ComfyFailureKind, detail: str) -> None:
        self.kind = kind
        self.detail = detail
        super().__init__(detail)


@dataclass(frozen=True, slots=True)
class ComfyProbe:
    """健康检查用的探测结果。"""

    configured: bool
    reachable: bool
    detail: str | None = None


class ComfyClient:
    def __init__(
        self,
        base_url: str | None,
        *,
        request_timeout_s: float = 60.0,
        probe_timeout_s: float = 5.0,
    ) -> None:
        self._base_url = (base_url or "").rstrip("/") or None
        self._request_timeout_s = request_timeout_s
        self._probe_timeout_s = probe_timeout_s

    @property
    def configured(self) -> bool:
        return self._base_url is not None

    def probe(self) -> ComfyProbe:
        """探测 `/system_stats`。任何失败都只返回 `reachable=False`，不抛异常。"""

        if self._base_url is None:
            return ComfyProbe(configured=False, reachable=False, detail="COMFY_BASE_URL 未配置")
        try:
            response = self._request("GET", "/system_stats", timeout=self._probe_timeout_s)
        except ComfyFailure as exc:
            return ComfyProbe(configured=True, reachable=False, detail=exc.detail)
        if response.status_code == 200:
            return ComfyProbe(configured=True, reachable=True)
        return ComfyProbe(
            configured=True, reachable=False, detail=f"HTTP {response.status_code}"
        )

    def submit(self, workflow: Mapping[str, Any], *, client_id: str) -> str:
        """提交一个工作流，返回 ComfyUI 的 `prompt_id`。"""

        response = self._request(
            "POST",
            "/prompt",
            timeout=self._request_timeout_s,
            json={"prompt": workflow, "client_id": client_id},
        )
        if response.status_code == 400:
            raise ComfyFailure("bad_response", _rejection_summary(response))
        if response.status_code != 200:
            raise ComfyFailure("http", f"ComfyUI /prompt 返回 HTTP {response.status_code}")
        prompt_id = self._json(response).get("prompt_id")
        if not isinstance(prompt_id, str) or not prompt_id:
            raise ComfyFailure("bad_response", "ComfyUI /prompt 响应缺少 prompt_id")
        return prompt_id

    def upload_image(self, data: bytes, *, filename: str) -> str:
        """把一张图送进 ComfyUI 的 input 目录，返回它对 `LoadImage` 可见的文件名（#72）。

        `filename` 固定（`drawrtai_up_<image_id>.png`）且带 `overwrite=true`：ComfyUI 只在
        没有 overwrite 时才会为了避让同名文件而加 ` (1)` 后缀，那样每超分一次就多留一份残渣。
        这里仍然用响应的 `name` 而不是请求里的名字去填 `LoadImage`——覆盖是 ComfyUI 的行为，
        不是我们的假设（ADR-0008 决定 1：远端后端删不掉这个文件，只能保证"有界"）。
        """

        response = self._request(
            "POST",
            "/upload/image",
            timeout=self._request_timeout_s,
            files={"image": (filename, data, "image/png")},
            data={"overwrite": "true", "type": "input"},
        )
        if response.status_code != 200:
            raise ComfyFailure("http", f"ComfyUI /upload/image 返回 HTTP {response.status_code}")
        name = self._json(response).get("name")
        if not isinstance(name, str) or not name:
            raise ComfyFailure("bad_response", "ComfyUI /upload/image 响应缺少 name")
        return name

    def history(self, prompt_id: str) -> dict[str, Any] | None:
        """取 `prompt_id` 的执行结果；尚未完成时返回 None（ComfyUI 回空对象）。"""

        response = self._request(
            "GET",
            f"/history/{quote(prompt_id, safe='')}",
            timeout=self._request_timeout_s,
        )
        if response.status_code == 404:
            return None
        if response.status_code != 200:
            raise ComfyFailure("http", f"ComfyUI /history 返回 HTTP {response.status_code}")
        entry = self._json(response).get(prompt_id)
        if isinstance(entry, dict) and entry:
            return entry
        return None

    def delete_history(self, prompt_id: str) -> None:
        """从 ComfyUI 的 `/history` 里删掉一个条目（#10）。

        它**不删磁盘文件**——ComfyUI 没有那样的 HTTP 接口；文件由 `ComfyArtifacts`
        在本机按 `COMFY_OUTPUT_DIR` 清。删历史的意义是让带着提示词明文的那条记录不留下来。
        """

        response = self._request(
            "POST",
            "/history",
            timeout=self._request_timeout_s,
            json={"delete": [prompt_id]},
        )
        if response.status_code != 200:
            raise ComfyFailure("http", f"ComfyUI /history 删除返回 HTTP {response.status_code}")

    def fetch_image(self, image: Mapping[str, Any]) -> bytes:
        """按 `/history` 里的一条图片描述取回字节。"""

        filename = image.get("filename")
        if not isinstance(filename, str) or not filename:
            raise ComfyFailure("bad_response", "/history 里的图片缺少 filename")
        params = {
            "filename": filename,
            "subfolder": str(image.get("subfolder") or ""),
            "type": str(image.get("type") or "output"),
        }
        response = self._request("GET", "/view", timeout=self._request_timeout_s, params=params)
        if response.status_code != 200:
            raise ComfyFailure("http", f"ComfyUI /view 返回 HTTP {response.status_code}")
        if not response.content:
            raise ComfyFailure("bad_response", "ComfyUI /view 返回空内容")
        return response.content

    def _request(self, method: str, path: str, *, timeout: float, **kwargs: Any) -> httpx.Response:
        base = self._require_base()
        try:
            with httpx.Client(timeout=timeout) as client:
                return client.request(method, base + path, **kwargs)
        except httpx.TimeoutException as exc:
            raise ComfyFailure("timeout", f"请求 ComfyUI 超时：{path}") from exc
        except httpx.HTTPError as exc:
            raise ComfyFailure("unreachable", f"连不上 ComfyUI：{exc}") from exc

    def _require_base(self) -> str:
        if self._base_url is None:
            raise ComfyFailure("unreachable", "COMFY_BASE_URL 未配置")
        return self._base_url

    @staticmethod
    def _json(response: httpx.Response) -> dict[str, Any]:
        try:
            data = response.json()
        except ValueError as exc:
            raise ComfyFailure("bad_response", "ComfyUI 返回的不是 JSON") from exc
        if not isinstance(data, dict):
            raise ComfyFailure("bad_response", "ComfyUI 返回的 JSON 不是对象")
        return data


def wait_for_result(
    client: ComfyClient,
    prompt_id: str,
    *,
    timeout_s: float,
    interval_s: float = 0.25,
) -> dict[str, Any]:
    """轮询 `/history` 直到这次执行有结果；超时或执行失败抛 `ComfyFailure`。

    worker（正式出图）、预热与真机冒烟共用这一份等待语义：拿不到结果就超时，
    ComfyUI 明确报错就直接失败——绝不把"没结果"当成"成功"。
    """

    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        entry = client.history(prompt_id)
        if entry is not None:
            status = entry.get("status")
            if isinstance(status, dict) and status.get("status_str") == "error":
                raise ComfyFailure("bad_response", "ComfyUI 报告执行失败")
            return entry
        time.sleep(interval_s)
    raise ComfyFailure("timeout", "等待 ComfyUI 结果超时")


def _rejection_summary(response: httpx.Response) -> str:
    """400 正文会回显工作流（含提示词），所以只保留结构与哈希，绝不落原文。"""

    body = response.content
    try:
        data = response.json()
    except ValueError:
        data = None
    top_level = sorted(data) if isinstance(data, dict) else []
    return (
        f"ComfyUI 拒绝工作流（HTTP 400，{len(body)} 字节，"
        f"body_sha256={hashlib.sha256(body).hexdigest()[:12]}，顶层字段={top_level}）"
    )
"""可编排的 ComfyUI 假服务（真实 HTTP，落在 AGENTS.md 约定的 `tests/fake_comfy.py`）。

它不用 mock 库，而是起一个真的 uvicorn 线程，实现后端实际会调的三条路径：

- `POST /prompt`   提交工作流，返回 `prompt_id`
- `GET  /history/{prompt_id}` 返回 `outputs`（含 `nudenet_verdict`）或空对象（未完成）
- `GET  /view`     按 filename 返回 PNG 字节
- `GET  /system_stats` 让健康检查看到"可达"
- `POST /upload/image` 接收后端推来的源图（#72）；`overwrite=true` 时同名覆盖，否则学真机
  加 ` (1)` 后缀。上传过的字节会被超分剧本拿去算产物尺寸（源图 ×4），这样端到端用例能断言
  2048/4096 那条规格，不必在测试里塞一张真的 4096 图。

六种剧本（`success` / `hit` / `hit_partial` / `timeout` / `http_500` / `verdict_missing`）通过
`server.fake.reset("hit", "success")` 编排；按提交顺序逐次消费，用完后重复 `default_scenario`。

除了剧本，还有两个编排把手（#8 起）：
`hold()` / `release()` 把 `/history` 按住，用来造「一个在跑、若干个在等」的确定状态；
`max_in_flight` 记录同时未出结果的 prompt 峰值——串行 worker 下必须是 1，是「不并发」的判据。

只绑定回环地址 `127.0.0.1`（ADR-0003 的进程内替身），不是任何主机地址。
"""

from __future__ import annotations

import json
import os
import struct
import threading
import uuid
import zlib
from collections import deque
from pathlib import Path
from typing import Any

import uvicorn
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import Response

from tests.fake_server import FakeHttpServer

SUCCESS = "success"
HIT = "hit"
HIT_PARTIAL = "hit_partial"
TIMEOUT = "timeout"
HTTP_500 = "http_500"
VERDICT_MISSING = "verdict_missing"
SCENARIOS = (SUCCESS, HIT, HIT_PARTIAL, TIMEOUT, HTTP_500, VERDICT_MISSING)

_CLEAN_COLOR = (30, 160, 90)
_CENSORED_COLOR = (220, 40, 40)


class FakeComfy:
    """假 ComfyUI 的状态与剧本；真正的 HTTP 路由在 `build_app()` 里。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._scenarios: deque[str] = deque()
        self.default_scenario = SUCCESS
        self._prompts: dict[str, dict[str, Any]] = {}
        self._files: dict[str, bytes] = {}
        self._requests: list[dict[str, Any]] = []
        self._views: list[str] = []
        self._gate: threading.Event | None = None
        self._in_flight: set[str] = set()
        self._max_in_flight = 0
        # #10：设置后，生成的 PNG 真的会落到这个目录（模拟 ComfyUI 的 --output-directory）。
        self.output_dir: Path | None = None
        # #10：POST /history 的返回码；非 200 用来验证"删 history 失败只降级为警告"。
        self.history_delete_status: int | None = None
        self._history_deletes: list[str] = []
        # #72：上传到 ComfyUI input 的源图（filename → bytes）与上传顺序。
        self._uploads: dict[str, bytes] = {}
        self._upload_names: list[str] = []
        # #72：POST /upload/image 的返回码；非 200 用来验证"上传失败映射 E_COMFY_DOWN"。
        self.upload_status: int | None = None

    # ---- 测试侧控制 -------------------------------------------------------
    def reset(self, *scenarios: str) -> None:
        """清空状态并按顺序排队剧本；不传则按 `default_scenario` 走。同时解除 `hold()`。"""

        for scenario in scenarios:
            if scenario not in SCENARIOS:
                raise ValueError(f"未知剧本 {scenario!r}，可选：{', '.join(SCENARIOS)}")
        with self._lock:
            self._scenarios = deque(scenarios)
            self._prompts.clear()
            self._files.clear()
            self._requests.clear()
            self._views.clear()
            self._gate = None
            self._in_flight.clear()
            self._max_in_flight = 0
            self._history_deletes.clear()
            self._uploads.clear()
            self._upload_names.clear()

    def hold(self) -> None:
        """按住 `/history`：在 `release()` 之前所有任务都停在"生成中"。

        队列语义（#8）需要"一个在跑、若干个在等"的可控状态；只靠让假服务变慢是碰运气，
        闸门则把并发窗口钉死。
        """

        with self._lock:
            self._gate = threading.Event()

    def release(self) -> None:
        with self._lock:
            gate, self._gate = self._gate, None
        if gate is not None:
            gate.set()

    def _held(self) -> bool:
        with self._lock:
            gate = self._gate
        return gate is not None and not gate.is_set()

    @property
    def requests(self) -> list[dict[str, Any]]:
        with self._lock:
            return list(self._requests)

    @property
    def prompt_ids(self) -> list[str]:
        """按提交顺序返回 ComfyUI 的 prompt_id（#10 的清理断言用）。"""

        with self._lock:
            return list(self._prompts)

    @property
    def history_deletes(self) -> list[str]:
        """被 `POST /history {"delete": [...]}` 删掉的 prompt_id。"""

        with self._lock:
            return list(self._history_deletes)

    @property
    def views(self) -> list[str]:
        """被 `/view` 取过的文件名——后端若"先下载再判断"，这里就会非空。"""

        with self._lock:
            return list(self._views)

    @property
    def uploads(self) -> dict[str, bytes]:
        """上传到 ComfyUI input 目录的文件（文件名 → 字节），用来断言"同名覆盖、有界"。"""

        with self._lock:
            return dict(self._uploads)

    @property
    def upload_names(self) -> list[str]:
        """按顺序记录每次 `/upload/image` 真正落盘的文件名（含被真机式重命名的情况）。"""

        with self._lock:
            return list(self._upload_names)

    @property
    def max_in_flight(self) -> int:
        """同时"已提交、还没拿到 `/history` 结果"的 prompt 最大数。

        串行 worker 必须先看到上一张的结果才会提交下一张，所以这个数必须是 1；
        大于 1 就说明后端在并发跑两个生成（#8 的 AC）。
        """

        with self._lock:
            return self._max_in_flight

    # ---- 服务侧内部 -------------------------------------------------------
    def _next_scenario(self) -> str:
        with self._lock:
            return self._scenarios.popleft() if self._scenarios else self.default_scenario

    def _record_request(self, body: dict[str, Any]) -> None:
        with self._lock:
            self._requests.append(body)

    def _register_prompt(self, prompt_id: str, scenario: str, workflow: dict[str, Any]) -> None:
        with self._lock:
            self._prompts[prompt_id] = {"scenario": scenario, "workflow": workflow}
            self._in_flight.add(prompt_id)
            self._max_in_flight = max(self._max_in_flight, len(self._in_flight))

    def _prompt(self, prompt_id: str) -> dict[str, Any] | None:
        with self._lock:
            return self._prompts.get(prompt_id)

    def _store_file(self, filename: str, data: bytes) -> None:
        with self._lock:
            self._files[filename] = data

    def _write_output(self, filename: str, data: bytes) -> None:
        """`output_dir` 配了就把字节真的写下去，模拟 ComfyUI 的输出目录（#10）。"""

        if self.output_dir is None:
            return
        self.output_dir.mkdir(parents=True, exist_ok=True)
        (self.output_dir / filename).write_bytes(data)

    def _record_view(self, filename: str) -> None:
        with self._lock:
            self._views.append(filename)

    def _record_history_delete(self, prompt_ids: list[Any]) -> None:
        with self._lock:
            self._history_deletes.extend(str(prompt_id) for prompt_id in prompt_ids)

    def _file(self, filename: str) -> bytes | None:
        with self._lock:
            return self._files.get(filename)

    def _prompt_ids(self) -> list[str]:
        with self._lock:
            return list(self._prompts)

    def _entry(self, prompt_id: str) -> dict[str, Any] | None:
        """构造一次执行的 `/history` 条目；未完成（timeout）返回 None。"""

        record = self._prompt(prompt_id)
        if record is None or record["scenario"] == TIMEOUT or self._held():
            return None
        scenario = record["scenario"]
        workflow = record["workflow"]
        count = _batch_size(workflow)
        blocked_indexes = _blocked_indexes(scenario, count)
        size = _upscale_output_size(workflow, self.uploads)
        images = []
        prefix = _filename_prefix(workflow, prompt_id)
        for index in range(count):
            blocked = index in blocked_indexes
            flavour = "censored" if blocked else "clean"
            filename = f"{prefix}_{index:02d}_{flavour}.png"
            color = _CENSORED_COLOR if blocked else _CLEAN_COLOR
            payload = _png_bytes(color, size)
            self._store_file(filename, payload)
            self._write_output(filename, payload)
            images.append({"filename": filename, "subfolder": "", "type": "output"})

        outputs: dict[str, Any] = {_save_node_id(workflow): {"images": images}}
        # 真机只为**跑过的节点**写 outputs：超分模板里没有 ApplyNudenet，所以那条执行的
        # `/history` 里根本不存在判定字段（#72 AC 要的正是这种形状）。
        review_node_id = _review_node_id(workflow)
        if review_node_id is not None and scenario != VERDICT_MISSING:
            outputs[review_node_id] = {
                "nudenet_verdict": [json.dumps(_verdict(scenario, count))]
            }
        # 结果被取走 = 这个 prompt 不再是 in-flight（串行 worker 的判据，见 max_in_flight）。
        with self._lock:
            self._in_flight.discard(prompt_id)
        return {"status": {"status_str": "success", "completed": True}, "outputs": outputs}

    def build_app(self) -> FastAPI:
        app = FastAPI(title="FakeComfyUI")
        fake = self

        @app.post("/prompt")
        async def submit_prompt(request: Request) -> dict[str, Any]:
            body = await request.json()
            if not isinstance(body, dict):
                raise HTTPException(status_code=400, detail="body must be a JSON object")
            scenario = fake._next_scenario()
            fake._record_request(body)
            if scenario == HTTP_500:
                raise HTTPException(status_code=500, detail="fake comfy failure")
            workflow = body.get("prompt")
            if not isinstance(workflow, dict) or not workflow:
                raise HTTPException(status_code=400, detail="missing prompt")
            prompt_id = uuid.uuid4().hex
            fake._register_prompt(prompt_id, scenario, workflow)
            return {"prompt_id": prompt_id, "number": len(fake._prompts), "node_errors": {}}

        @app.get("/history/{prompt_id}")
        async def get_history(prompt_id: str) -> dict[str, Any]:
            entry = fake._entry(prompt_id)
            return {} if entry is None else {prompt_id: entry}

        @app.get("/history")
        async def list_history() -> dict[str, Any]:
            return {
                prompt_id: entry
                for prompt_id in fake._prompt_ids()
                if (entry := fake._entry(prompt_id)) is not None
            }

        @app.get("/view")
        async def view(
            filename: str = Query(...),
            subfolder: str = "",
            folder_type: str = Query("output", alias="type"),
        ) -> Response:
            del subfolder, folder_type
            fake._record_view(filename)
            data = fake._file(filename)
            if data is None:
                raise HTTPException(status_code=404, detail="unknown filename")
            return Response(content=data, media_type="image/png")

        @app.get("/system_stats")
        async def system_stats() -> dict[str, Any]:
            return {"system": {"os": "nt", "comfyui_version": "0.45.6"}}

        @app.post("/history")
        async def delete_history(request: Request) -> Response:
            """ComfyUI 的 `POST /history {"delete": [...]}`（#10 清理 history 用）。"""

            body = await request.json()
            if fake.history_delete_status not in (None, 200):
                return Response(status_code=fake.history_delete_status)
            to_delete = body.get("delete") if isinstance(body, dict) else None
            if isinstance(to_delete, list):
                fake._record_history_delete(to_delete)
            return Response(status_code=200)

        @app.post("/upload/image")
        async def upload_image(request: Request) -> Any:
            """ComfyUI 的 `POST /upload/image`（multipart，#72）。

            行为对齐 0.45.6：`overwrite=true` 时同名覆盖；否则为避让同名文件加 ` (1)`、` (2)`…
            后缀。后端只要按响应里的 `name` 去填 `LoadImage`，两种分支都能跑对。
            """

            if fake.upload_status not in (None, 200):
                return Response(status_code=fake.upload_status)
            body = await request.body()
            fields = _parse_multipart(body, request.headers.get("content-type", ""))
            image = fields.get("image")
            if image is None or not image[0]:
                return Response(status_code=400)
            filename = image[0]
            overwrite = fields.get("overwrite", (None, b""))[1] in (b"true", b"1")
            with fake._lock:
                name = filename
                if not overwrite:
                    stem, suffix = os.path.splitext(filename)
                    index = 1
                    while name in fake._uploads:
                        name = f"{stem} ({index}){suffix}"
                        index += 1
                fake._uploads[name] = image[1]
                fake._upload_names.append(name)
            return {"name": name, "subfolder": "", "type": "input"}

        return app


class FakeComfyServer(FakeHttpServer):
    """在后台线程里跑 uvicorn；`with FakeComfyServer() as server:` 即可用。"""

    label = "假 ComfyUI"

    def __init__(self) -> None:
        self.fake = FakeComfy()
        super().__init__(self.fake.build_app())


def _batch_size(workflow: dict[str, Any]) -> int:
    for node in workflow.values():
        if isinstance(node, dict) and node.get("class_type") == "EmptyLatentImage":
            inputs = node.get("inputs")
            if isinstance(inputs, dict):
                value = inputs.get("batch_size")
                if isinstance(value, int) and 1 <= value <= 4:
                    return value
    return 1


def _blocked_indexes(scenario: str, count: int) -> set[int]:
    """命中剧本：`hit` 整批命中，`hit_partial` 只命中第二张（批次只有一张时退化为第一张）。"""

    if scenario == HIT:
        return set(range(count))
    if scenario == HIT_PARTIAL:
        return {1} if count > 1 else {0}
    return set()


def _verdict(scenario: str, count: int) -> dict[str, Any]:
    blocked_indexes = _blocked_indexes(scenario, count)
    return {
        "schema": "drawrtai.nudenet.verdict/1",
        "blocked": bool(blocked_indexes),
        "image_count": count,
        "min_score": 0.3,
        "censor_method": "image",
        "ignored_class_ids": [],
        "images": [
            {
                "index": index,
                "blocked": index in blocked_indexes,
                "max_score": 0.91 if index in blocked_indexes else 0.11,
                # 真实节点把**所有**检出都写进 hits（含没到阈值的低分标签），
                # 所以"没命中"不等于"hits 为空"（见 vendor/ComfyUI-Nudenet/PATCH.md）。
                "hits": [
                    {
                        "label": (
                            "FEMALE_BREAST_EXPOSED"
                            if index in blocked_indexes
                            else "FACE_FEMALE"
                        ),
                        "score": 0.91 if index in blocked_indexes else 0.11,
                        "box": [0, 0, 64, 64],
                    }
                ],
            }
            for index in range(count)
        ],
    }


def _save_node_id(workflow: dict[str, Any]) -> str:
    """按保存节点取 outputs 的键：真机模板的节点 id 由角色定位，不写死。"""

    for node_id, node in workflow.items():
        if isinstance(node, dict) and str(node.get("class_type", "")).startswith("SaveImage"):
            return node_id
    return "11"


def _filename_prefix(workflow: dict[str, Any], prompt_id: str) -> str:
    """保存节点写进 `filename_prefix` 的那串前缀（真机 `drawrtai_<task_id>`）。"""

    for node in workflow.values():
        if isinstance(node, dict) and str(node.get("class_type", "")).startswith("SaveImage"):
            inputs = node.get("inputs")
            if isinstance(inputs, dict):
                prefix = inputs.get("filename_prefix")
                if isinstance(prefix, str) and prefix:
                    return prefix
    return f"drawrtai_{prompt_id[:8]}"


def _review_node_id(workflow: dict[str, Any]) -> str | None:
    """工作流里的审核节点 id；没有就返回 None（超分模板就是这种）。"""

    for node_id, node in workflow.items():
        if isinstance(node, dict) and node.get("class_type") == "ApplyNudenet":
            return node_id
    return None


def _png_bytes(rgb: tuple[int, int, int], size: tuple[int, int] = (1, 1)) -> bytes:
    """最小合法 PNG（默认 1×1 真彩色），不依赖 Pillow。超分剧本会按源图 ×4 生成尺寸。"""

    width, height = size

    def chunk(tag: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data))
            + tag
            + data
            + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
        )

    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    raw_scanline = b"\x00" + bytes(rgb) * width
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(raw_scanline * height))
        + chunk(b"IEND", b"")
    )


def _png_size(data: bytes) -> tuple[int, int]:
    """从 PNG 头取尺寸（IHDR 紧跟 8 字节签名 + 4 字节长度 + 4 字节类型）。"""

    if len(data) < 24 or not data.startswith(b"\x89PNG\r\n\x1a\n"):
        return (1, 1)
    width, height = struct.unpack(">II", data[16:24])
    return (max(1, width), max(1, height))


def _upscale_output_size(
    workflow: dict[str, Any], uploads: dict[str, bytes]
) -> tuple[int, int]:
    """超分剧本：产物 = 上传的源图 ×4；出图剧本仍是 1×1（测试不关心像素）。"""

    if not any(
        isinstance(node, dict) and node.get("class_type") == "ImageUpscaleWithModel"
        for node in workflow.values()
    ):
        return (1, 1)
    for node in workflow.values():
        if not isinstance(node, dict) or node.get("class_type") != "LoadImage":
            continue
        inputs = node.get("inputs")
        name = inputs.get("image") if isinstance(inputs, dict) else None
        data = uploads.get(name) if isinstance(name, str) else None
        if data:
            width, height = _png_size(data)
            return (width * 4, height * 4)
    return (1, 1)


def _parse_multipart(
    body: bytes, content_type: str
) -> dict[str, tuple[str | None, bytes]]:
    """极简 multipart/form-data 解析：够读 `image` 文件与 `overwrite` 文本字段。

    只用标准库：CI 不装 `python-multipart`，而假服务的职责是"像 ComfyUI 那样收图"，
    不是把表单库也拖进依赖。解析不出来就返回空字典 → 400，调用方会立刻看到。
    """

    boundary = ""
    for part in content_type.split(";"):
        key, _, value = part.strip().partition("=")
        if key.lower() == "boundary":
            boundary = value.strip().strip('"')
    if not boundary:
        return {}

    fields: dict[str, tuple[str | None, bytes]] = {}
    delimiter = b"--" + boundary.encode("ascii")
    for chunk in body.split(delimiter):
        head, separator, payload = chunk.partition(b"\r\n\r\n")
        if not separator:
            continue
        name = None
        filename = None
        for line in head.decode("utf-8", "replace").split("\r\n"):
            if line.lower().startswith("content-disposition:"):
                for attribute in line.split(";"):
                    attribute = attribute.strip()
                    if attribute.startswith("name="):
                        name = attribute[5:].strip('"')
                    elif attribute.startswith("filename="):
                        filename = attribute[9:].strip('"')
        if name is None:
            continue
        fields[name] = (filename, payload.removesuffix(b"\r\n"))
    return fields



def main(argv: list[str] | None = None) -> int:
    """独立启动假 ComfyUI：`python tests/fake_comfy.py --port 8188`。

    这样 `scripts/verify/*.py --base-url http://127.0.0.1:8188` 就有东西可指，
    不需要真机也能把四个脚本的 HTTP 路径跑一遍。
    """

    import argparse

    parser = argparse.ArgumentParser(description="启动可编排的假 ComfyUI 服务")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8188)
    parser.add_argument("--scenario", choices=SCENARIOS, default=SUCCESS)
    args = parser.parse_args(argv)

    fake = FakeComfy()
    fake.default_scenario = args.scenario
    print(f"Fake ComfyUI: http://{args.host}:{args.port} scenario={args.scenario}")
    uvicorn.run(
        fake.build_app(),
        host=args.host,
        port=args.port,
        log_level="warning",
        access_log=False,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

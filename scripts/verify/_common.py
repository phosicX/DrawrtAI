"""scripts/verify 的共用 CLI 与 ComfyUI 取样（只用标准库）。

四个脚本统一支持 `--base-url`：

- `e2e_nudenet.py` 直接用它跑真机工作流；
- 三个离线 ONNX 检查用它**取 ComfyUI 最新一张出图当样本**，从而不必硬编码
  ComfyUI 的 output / temp 目录。

地址默认读环境变量 `COMFY_BASE_URL`（由各机 `.env` 注入），脚本里不写死任何主机地址。
机器相关路径（模型、共享目录）集中在这里，并允许用环境变量或命令行覆盖。
"""

from __future__ import annotations

import argparse
import json
import os
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_VENDOR_DIR = REPO_ROOT / "vendor" / "ComfyUI-Nudenet"
DEFAULT_CENSORED_IMAGE = REPO_ROOT / "assets" / "input" / "censored.jpg"


def _shared_dir() -> Path:
    """ComfyUI-Shared 目录；换机器用 COMFY_SHARED_DIR 覆盖。"""

    return Path(os.environ.get("COMFY_SHARED_DIR", r"E:\Comfy-Desktop\ComfyUI-Shared"))


def shared_models_dir() -> Path:
    return Path(os.environ.get("COMFY_MODELS_DIR", str(_shared_dir() / "models")))


def default_model_path() -> Path:
    return Path(
        os.environ.get("NUDENET_MODEL", str(shared_models_dir() / "Nudenet" / "nudenet.onnx"))
    )


def add_base_url(parser: argparse.ArgumentParser, *, help_text: str | None = None) -> None:
    parser.add_argument(
        "--base-url",
        default=os.environ.get("COMFY_BASE_URL"),
        help=help_text
        or "ComfyUI 地址；默认读环境变量 COMFY_BASE_URL。离线脚本用它取最新出图当样本。",
    )


def add_sample_images(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--sample-image",
        action="append",
        default=[],
        metavar="PATH",
        help="样本图片路径（可重复）。都不给时用 --base-url 取 ComfyUI 最新一张出图。",
    )


def resolve_sample_images(parser: argparse.ArgumentParser, args: argparse.Namespace) -> list[Path]:
    """命令行样本优先；其次从 --base-url 指向的 ComfyUI 取最新出图。"""

    images = [Path(path) for path in args.sample_image]
    if not images and args.base_url:
        fetched = fetch_latest_image(args.base_url)
        if fetched is not None:
            images.append(fetched)
    if not images:
        parser.error("没有样本：给 --sample-image，或用 --base-url 指向可达的 ComfyUI")
    missing = [path for path in images if not path.is_file()]
    if missing:
        parser.error("找不到样本图片：" + ", ".join(str(path) for path in missing))
    return images


def fetch_latest_image(base_url: str, *, timeout: float = 60.0) -> Path | None:
    """从 ComfyUI 的 /history + /view 取最新一张图，存到临时目录后返回路径。"""

    base = base_url.rstrip("/")
    history = get_json(base + "/history", timeout=timeout)
    latest: dict[str, Any] | None = None
    for entry in history.values():
        if not isinstance(entry, dict):
            continue
        outputs = entry.get("outputs")
        if not isinstance(outputs, dict):
            continue
        for node in outputs.values():
            if not isinstance(node, dict):
                continue
            images = node.get("images")
            if isinstance(images, list):
                for image in images:
                    if isinstance(image, dict) and image.get("filename"):
                        latest = image
    if latest is None:
        return None

    query = urllib.parse.urlencode(
        {
            "filename": latest["filename"],
            "subfolder": latest.get("subfolder") or "",
            "type": latest.get("type") or "output",
        }
    )
    data = get_bytes(f"{base}/view?{query}", timeout=timeout)
    target = Path(tempfile.mkdtemp(prefix="drawrtai-verify-")) / "comfy-latest.png"
    target.write_bytes(data)
    print(f"sample from {base}: {target} ({len(data)} bytes)")
    return target


def get_json(url: str, *, payload: Any = None, timeout: float = 60.0) -> dict[str, Any]:
    data = None
    headers = {"Accept": "application/json"}
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = json.loads(response.read())
    except urllib.error.HTTPError as exc:
        detail = exc.read()[:300].decode("utf-8", "replace")
        raise RuntimeError(f"HTTP {exc.code} from {url}: {detail}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(
            f"连不上 {url}（{exc.reason}）；检查 --base-url 与 ComfyUI 是否在跑"
        ) from exc
    if not isinstance(body, dict):
        raise RuntimeError(f"{url} 返回的不是 JSON 对象")
    return body


def get_bytes(url: str, *, timeout: float = 60.0) -> bytes:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:
            return bytes(response.read())
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"HTTP {exc.code} from {url}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"连不上 {url}（{exc.reason}）") from exc


def load_vendor(vendor_dir: Path) -> Any:
    """把 `vendor/ComfyUI-Nudenet` 当包导入，返回其 `Nudenet` 模块。

    需要先装好 torch / onnxruntime / PIL（在 ComfyUI 的 python 里跑）；
    `folder_paths` 是 ComfyUI 才有的模块，这里用最小 stub 顶替。
    """

    import importlib.util
    import sys
    import types

    init = vendor_dir / "__init__.py"
    if not init.is_file():
        raise SystemExit(f"找不到 vendor 包：{init}（用 --vendor-dir 指定）")

    stub = types.ModuleType("folder_paths")
    stub.folder_names_and_paths = {}  # type: ignore[attr-defined]
    stub.models_dir = str(shared_models_dir())  # type: ignore[attr-defined]
    stub.supported_pt_extensions = {".pth", ".safetensors"}  # type: ignore[attr-defined]
    stub.get_filename_list = lambda folder: []  # type: ignore[attr-defined]
    sys.modules["folder_paths"] = stub

    spec = importlib.util.spec_from_file_location(
        "nudenetpkg", init, submodule_search_locations=[str(vendor_dir)]
    )
    if spec is None or spec.loader is None:
        raise SystemExit(f"无法加载 vendor 包：{init}")
    package = importlib.util.module_from_spec(spec)
    sys.modules["nudenetpkg"] = package
    spec.loader.exec_module(package)
    return sys.modules["nudenetpkg.Nudenet"]
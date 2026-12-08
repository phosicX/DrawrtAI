r"""演示前预热：把清单里的模型真正载入 ComfyUI（#10）。

    .\.venv\Scripts\python.exe scripts\warmup.py
    .\.venv\Scripts\python.exe scripts\warmup.py --model Anima_base-v1.0
    .\.venv\Scripts\python.exe scripts\warmup.py --model Anima_base-v1.0 `
        --model WAI-illustrious_v17.0

地址与清单全部来自 `.env`（`COMFY_BASE_URL` / `DRAWRTAI_MODEL_MANIFEST`），
也可以用 `--base-url` 临时覆盖；本脚本不写死任何主机地址。

输出保持 ASCII，避免 Windows 控制台按 GBK 解码时乱码。退出码：
  0 = 全部预热成功
  1 = 至少一个模型失败（原因逐行打印）
  2 = 配置缺失或 ComfyUI 不可达（演示前必须修）

8 GB 显存一次只留得住一个模型：预热多个模型时最后跑的那个才是"热"的。默认只预热
清单里的 `default_model`——演示通常只用它；要换模型演示就显式 `--model` 指定。
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from app.core.config import Settings  # noqa: E402
from app.services.comfy import ComfyClient  # noqa: E402
from app.services.model_catalogue import ManifestError, load_catalogue  # noqa: E402
from app.services.warmup import warm_up  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Load model checkpoints into ComfyUI before a demo"
    )
    parser.add_argument("--base-url", help="ComfyUI base URL; defaults to COMFY_BASE_URL from .env")
    parser.add_argument(
        "--model",
        action="append",
        dest="models",
        metavar="NAME",
        help="model name from docs/model.yaml (repeatable); defaults to the manifest default_model",
    )
    parser.add_argument("--timeout", type=float, default=300.0, help="per-model timeout in seconds")
    args = parser.parse_args(argv)

    settings = Settings.from_env()
    base_url = (args.base_url or settings.comfy_base_url or "").rstrip("/")
    if not base_url:
        print("warmup: COMFY_BASE_URL is not configured (see .env.example)", file=sys.stderr)
        return 2

    comfy = ComfyClient(
        base_url,
        request_timeout_s=settings.comfy_request_timeout_s,
        probe_timeout_s=settings.comfy_probe_timeout_s,
    )
    probe = comfy.probe()
    if not probe.reachable:
        print(f"warmup: ComfyUI unreachable at {base_url}: {probe.detail}", file=sys.stderr)
        return 2

    try:
        catalogue = load_catalogue(settings.model_manifest_path)
    except ManifestError as exc:
        print(f"warmup: model manifest unusable: {exc}", file=sys.stderr)
        return 2

    print(f"warmup: ComfyUI {base_url}")
    results = warm_up(
        comfy,
        catalogue,
        models=args.models,
        workflow_dir=settings.workflow_dir,
        output_dir=settings.comfy_output_dir,
        timeout_s=args.timeout,
    )
    for result in results:
        if result.ok:
            print(f"warmup ok   model={result.model} elapsed={result.elapsed_s:.1f}s")
        else:
            print(
                f"warmup FAIL model={result.model} elapsed={result.elapsed_s:.1f}s "
                f"reason={result.detail}"
            )

    return 0 if all(result.ok for result in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
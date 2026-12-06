r"""End-to-end check of the DrawrtAI Nudenet patch through a ComfyUI.

Runs three cases across the two repo workflows against the ComfyUI at `--base-url`
and pulls `nudenet_verdict` out of /history, i.e. exactly what the backend will consume.

Case 2 forces a hit by censoring FACE_FEMALE at min_score=0.05 so we can prove
the CENSORED card + blocked=True path end to end. Benign prompts only.
Case 2 only proves a real hit on a **real** ComfyUI; when `--base-url` points at
`tests/fake_comfy.py` it merely exercises the same HTTP path (the fake ignores
node-level edits and returns its configured scenario).

    python scripts\verify\e2e_nudenet.py --base-url http://<host>:8188
    # 或者让 COMFY_BASE_URL 提供地址
    python scripts\verify\e2e_nudenet.py

工作流模板取自仓库 `assets/workflow/`，不写死本机绝对路径。
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _common import REPO_ROOT, add_base_url, get_json  # noqa: E402

WORKFLOW_DIR = REPO_ROOT / "assets" / "workflow"
MERGE = WORKFLOW_DIR / "[API] Txt2Img (Merge).json"
UNET = WORKFLOW_DIR / "[API] Txt2Img (UNet).json"
POS = (
    "1girl, solo, reading a book in a sunlit library, detailed background, "
    "masterpiece, best quality"
)
NEG = "nsfw, nude, gore, text, watermark, lowres, bad anatomy"


def load_workflow(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise SystemExit(f"找不到工作流模板：{path}")
    with path.open(encoding="utf-8") as handle:
        workflow = json.load(handle)
    if not isinstance(workflow, dict):
        raise SystemExit(f"工作流模板不是 JSON 对象：{path}")
    return workflow


def run(
    base: str,
    name: str,
    workflow_path: Path,
    pos_node: str,
    neg_node: str,
    timeout: float,
    mutate: Callable[[dict[str, Any]], None] | None = None,
) -> bool:
    workflow = load_workflow(workflow_path)
    workflow[pos_node]["inputs"]["text"] = POS
    workflow[neg_node]["inputs"]["text"] = NEG
    if mutate:
        mutate(workflow)

    started = time.time()
    response = get_json(
        base + "/prompt",
        payload={"client_id": str(uuid.uuid4()), "prompt": workflow},
        timeout=timeout,
    )
    prompt_id = response["prompt_id"]
    print(f"\n=== {name} ===")
    print(
        f"prompt_id={prompt_id} number={response.get('number')} "
        f"node_errors={response.get('node_errors')}"
    )

    while True:
        history = get_json(base + f"/history/{prompt_id}", timeout=timeout)
        if history:
            break
        if time.time() - started > timeout:
            print(f"TIMEOUT after {timeout:.0f}s")
            return False
        time.sleep(1)

    elapsed = time.time() - started
    entry = history[prompt_id]
    status = entry.get("status", {})
    print(
        f"wall={elapsed:.1f}s status={status.get('status_str')} completed={status.get('completed')}"
    )
    if status.get("status_str") != "success":
        print("messages:", json.dumps(status.get("messages"), ensure_ascii=False)[:800])
        return False

    ok = True
    saw_verdict = False
    for node_id, output in entry.get("outputs", {}).items():
        keys = sorted(output.keys())
        verdicts = output.get("nudenet_verdict")
        files = [image.get("filename") for image in output.get("images", [])]
        print(f"  node {node_id}: keys={keys} files={files}")
        if verdicts:
            saw_verdict = True
            verdict = json.loads(verdicts[0])
            images = [
                {
                    "blocked": image["blocked"],
                    "max": image["max_score"],
                    "labels": [hit["label"] for hit in image["hits"]],
                }
                for image in verdict["images"]
            ]
            print(
                f"    verdict.blocked={verdict['blocked']} min_score={verdict['min_score']} "
                f"images={images}"
            )
    if not saw_verdict:
        # verdict 与图片通常在两个不同节点上（Nudenet 节点 / SaveImage 节点），
        # 所以按"整次执行有没有 verdict"判断，而不是按单个节点。
        print("    !! 整个执行结果里没有 nudenet_verdict（后端会按 E_REVIEW_DOWN fail-closed）")
        ok = False
    return ok


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="跑两个工作流并检查 /history 里的 nudenet_verdict")
    add_base_url(parser, help_text="ComfyUI 地址；默认读环境变量 COMFY_BASE_URL")
    parser.add_argument("--timeout", type=float, default=300.0, help="单个工作流的等待上限（秒）")
    args = parser.parse_args(argv)

    if not args.base_url:
        parser.error("需要 --base-url，或先用 .env 提供 COMFY_BASE_URL")
    base = str(args.base_url).rstrip("/")

    def force_hit(workflow: dict[str, Any]) -> None:
        workflow["8"]["inputs"]["FACE_FEMALE"] = True  # class 1 -> now censored
        workflow["9"]["inputs"]["min_score"] = 0.05
        workflow["11"]["inputs"]["filename_prefix"] = "drawrtai_e2e_censored"

    results = [
        run(base, "1. Merge / WAI-illustrious (workflow defaults, expect blocked=False)",
            MERGE, "3", "4", args.timeout),
        run(base, "2. Merge / forced hit on FACE_FEMALE (expect blocked=True + CENSORED card)",
            MERGE, "3", "4", args.timeout, force_hit),
        run(base, "3. UNet / Anima (expect runs, verdict present)", UNET, "5", "6", args.timeout),
    ]
    return 0 if all(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
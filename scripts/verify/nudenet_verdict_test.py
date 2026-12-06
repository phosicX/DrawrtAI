r"""Offline check of the vendored ComfyUI-Nudenet patch (no ComfyUI restart needed).

Run with ComfyUI's own python (it has torch / cv2 / onnxruntime / PIL):

    & "<ComfyUI>\.venv\Scripts\python.exe" scripts\verify\nudenet_verdict_test.py

Sample image: the newest ComfyUI output when `--base-url` (or COMFY_BASE_URL) is set,
otherwise pass `--sample-image <path>`. CENSORED card comes from the repo `assets/input/`.

What it proves:
  1. nudenet_execute() returns (image, verdicts) with per-image hits.
  2. ApplyNudenet.apply_nudenet() returns the {"ui": {"nudenet_verdict": [json]}, "result": (...)}
     dict that ComfyUI's execution.py turns into /history outputs.
  3. The workflow's label whitelist really means "ids NOT censored".
  4. full_image_overlay actually replaces the frame with censored.jpg (the CENSORED card).
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _common import (  # noqa: E402
    DEFAULT_CENSORED_IMAGE,
    DEFAULT_VENDOR_DIR,
    add_base_url,
    add_sample_images,
    default_model_path,
    load_vendor,
    resolve_sample_images,
)

TRUE_LABELS = [
    "BUTTOCKS_EXPOSED",
    "FEMALE_BREAST_EXPOSED",
    "FEMALE_GENITALIA_EXPOSED",
    "MALE_BREAST_EXPOSED",
    "ANUS_EXPOSED",
    "MALE_GENITALIA_EXPOSED",
]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="离线验证 Nudenet 补丁的 verdict 与 CENSORED 替换")
    add_base_url(parser)
    add_sample_images(parser)
    parser.add_argument("--vendor-dir", type=Path, default=DEFAULT_VENDOR_DIR)
    parser.add_argument("--model", type=Path, default=default_model_path())
    parser.add_argument("--censored-image", type=Path, default=DEFAULT_CENSORED_IMAGE)
    args = parser.parse_args(argv)

    if not args.model.is_file():
        parser.error(f"找不到 ONNX 模型：{args.model}（用 --model 指定）")
    if not args.censored_image.is_file():
        parser.error(f"找不到 CENSORED 占位图：{args.censored_image}（用 --censored-image 指定）")
    sample = resolve_sample_images(parser, args)[0]

    import numpy as np
    import onnxruntime
    import torch
    from PIL import Image

    Nudenet: Any = load_vendor(args.vendor_dir)
    ApplyNudenet = Nudenet.ApplyNudenet

    session = onnxruntime.InferenceSession(str(args.model), providers=["CPUExecutionProvider"])
    input_meta = session.get_inputs()[0]
    model = {
        "session": session,
        "input_width": input_meta.shape[2],
        "input_height": input_meta.shape[3],
        "input_name": input_meta.name,
    }
    print(f"onnx input={input_meta.name} {input_meta.shape} providers={session.get_providers()}")

    def load_tensor(path: Path) -> Any:
        image = Image.open(path).convert("RGB")
        array = np.asarray(image, dtype=np.float32) / 255.0
        return torch.from_numpy(array).unsqueeze(0)

    generated = load_tensor(sample)
    overlay = load_tensor(args.censored_image)
    alpha = torch.zeros((1, 64, 64), dtype=torch.float32)  # JPEG -> ComfyUI LoadImage mask is zeros
    censored_ref = (
        np.asarray(Image.open(args.censored_image).convert("RGB"), dtype=np.float32) / 255.0
    )
    print(f"source image: {sample} shape={tuple(generated.shape)}")

    # FilteredLabel emits the ids whose toggle is False -> the "do not censor" list.
    whitelist = [
        class_id
        for class_id, label in Nudenet.CLASSIDS_LABELS_MAPPING.items()
        if label not in TRUE_LABELS
    ]

    cases = [
        ("A: workflow settings (whitelist, min_score=0.3)", whitelist, 0.3),
        ("B: force-censor everything (ignored=[], min_score=0.05)", [], 0.05),
        ("C: workflow settings on a 2-image batch", whitelist, 0.3),
    ]

    for name, ignored_ids, min_score in cases:
        batch = generated.repeat(2, 1, 1, 1) if name.startswith("C") else generated
        started = time.perf_counter()
        output, verdicts = Nudenet.nudenet_execute(
            nudenet_model=model,
            input_images=batch,
            censor_method="image",
            filtered_labels=ignored_ids,
            min_score=min_score,
            blocks=3,
            block_count_scaling="fixed",
            overlay_image=overlay,
            overlay_strength=1.0,
            alpha_mask=alpha,
            full_image_overlay=True,
        )
        elapsed_ms = (time.perf_counter() - started) * 1000
        out_np = output[0].detach().cpu().numpy()
        mean = [round(float(value), 1) for value in out_np.reshape(-1, 3).mean(axis=0)]
        distance_to_card = float(np.abs(out_np - censored_ref).mean())
        print(f"\n--- {name}  ({elapsed_ms:.0f} ms, batch={output.shape[0]})")
        print(
            f"    blocked={[v['blocked'] for v in verdicts]} "
            f"max_score={[v['max_score'] for v in verdicts]}"
        )
        print(
            f"    hits={[[(h['label'], h['score']) for h in v['hits']] for v in verdicts]}"
        )
        replaced = "MATCHES CENSORED CARD" if distance_to_card < 0.02 else "not replaced"
        print(
            f"    out mean={mean} mean|out-censored.jpg|={distance_to_card:.4f} ({replaced})"
        )

    # --- the exact object ComfyUI consumes ------------------------------------
    node = ApplyNudenet()
    payload = node.apply_nudenet(
        nudenet_model=model,
        image=generated,
        filtered_labels=whitelist,
        censor_method="image",
        min_score=0.3,
        blocks=3,
        block_count_scaling="fixed",
        overlay_image=overlay,
        overlay_strength=1.0,
        alpha_mask=alpha,
        full_image_overlay=True,
    )
    print("\n=== ApplyNudenet return ===")
    print("type:", type(payload).__name__, "keys:", sorted(payload.keys()))
    print(
        "result:",
        type(payload["result"]).__name__,
        len(payload["result"]),
        payload["result"][0].shape,
    )
    verdict = json.loads(payload["ui"]["nudenet_verdict"][0])
    print("verdict.schema:", verdict["schema"])
    print(
        "verdict.blocked:",
        verdict["blocked"],
        "| image_count:",
        verdict["image_count"],
        "| min_score:",
        verdict["min_score"],
    )
    print("verdict.ignored_class_ids:", verdict["ignored_class_ids"])
    print("verdict.images[0]:", json.dumps(verdict["images"][0], ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
"""Diagnose whether nudenet.onnx is actually producing detections.

Compares the pack's own preprocessing (read_image: uint8 transpose, no /255)
against a float32 0..1 preprocessing, and dumps raw class scores BEFORE the
0.25 NMS cut, so we can tell "model sees nothing" from "threshold ate it".

Sample images: `--sample-image` (repeatable), or the newest ComfyUI output when
`--base-url` / COMFY_BASE_URL is set. Run with ComfyUI's python.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _common import (  # noqa: E402
    DEFAULT_VENDOR_DIR,
    add_base_url,
    add_sample_images,
    default_model_path,
    load_vendor,
    resolve_sample_images,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="诊断 nudenet.onnx 的原始分数")
    add_base_url(parser)
    add_sample_images(parser)
    parser.add_argument("--vendor-dir", type=Path, default=DEFAULT_VENDOR_DIR)
    parser.add_argument("--model", type=Path, default=default_model_path())
    args = parser.parse_args(argv)

    if not args.model.is_file():
        parser.error(f"找不到 ONNX 模型：{args.model}（用 --model 指定）")
    samples = resolve_sample_images(parser, args)

    import numpy as np
    import onnxruntime
    from PIL import Image

    Nudenet: Any = load_vendor(args.vendor_dir)

    session = onnxruntime.InferenceSession(str(args.model), providers=["CPUExecutionProvider"])
    input_meta = session.get_inputs()[0]
    print(f"model input: name={input_meta.name} shape={input_meta.shape} type={input_meta.type}")
    print(f"available providers: {onnxruntime.get_available_providers()}")
    output_meta = session.get_outputs()[0]
    print(
        f"model output: name={output_meta.name} shape={output_meta.shape} "
        f"type={output_meta.type}"
    )

    def raw_scores(path: Path, mode: str) -> tuple[Any, float, list[tuple[str, float]], int]:
        image = Image.open(path).convert("RGB")
        preprocessed, _resized, _pad_left, _pad_top = Nudenet.read_image(
            np.asarray(image, dtype=np.float32) / 255.0, input_meta.shape[2]
        )
        # "pack" = exactly what the pack feeds today (uint8 -> transposed)
        data = preprocessed if mode == "pack" else preprocessed.astype(np.float32) / 255.0
        data = data.astype(input_meta.type.replace("tensor(", "").replace(")", ""))
        output = session.run(None, {input_meta.name: data})[0]
        flat = np.squeeze(output)
        matrix = np.transpose(flat)
        classes = matrix[:, 4:]
        per_class_max = classes.max(axis=0)
        order = np.argsort(-per_class_max)[:5]
        top = [
            (
                Nudenet.CLASSIDS_LABELS_MAPPING.get(int(index), f"class{index}"),
                round(float(per_class_max[index]), 4),
            )
            for index in order
        ]
        boxes_above = int((classes.max(axis=1) >= 0.25).sum())
        return output.shape, round(float(per_class_max.max()), 4), top, boxes_above

    print(f"\ncandidates ({len(samples)}):")
    for sample in samples:
        print("  ", sample, sample.stat().st_size, "bytes")

    for sample in samples:
        for mode in ("pack", "float"):
            try:
                shape, maximum, top, boxes = raw_scores(sample, mode)
                print(
                    f"\n{sample.name} [{mode}] out={shape} max={maximum} boxes>=0.25={boxes}"
                )
                print(f"    top: {top}")
            except Exception as exc:  # noqa: BLE001 - 诊断脚本要把失败打出来
                print(f"\n{sample.name} [{mode}] FAILED: {type(exc).__name__}: {exc}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
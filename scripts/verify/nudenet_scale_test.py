"""Decide whether nudenet.onnx expects 0..1 or 0..255 float32 input.

The vendored pack feeds 0..1 (its `image_data = img.astype("float32")` line is
dead code, so the tensor keeps whatever range the caller supplied). Upstream
notAI-tech/NudeNet feeds cv2 uint8 -> float32 0..255. If the model is blind at
0..1, that alone explains "zero detections on every image".

Samples come from `--sample-image` (repeatable) or the newest ComfyUI output when
`--base-url` / COMFY_BASE_URL is set. Only benign images should be used.
Run with ComfyUI's python (numpy / PIL / onnxruntime).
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
    parser = argparse.ArgumentParser(description="比较 0..1 与 0..255 两种输入的检测分数")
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
    size = int(input_meta.shape[2])

    def scores_for(path: Path, scale: float) -> tuple[float, list[tuple[str, float]], int]:
        image = Image.open(path).convert("RGB")
        array = np.asarray(image, dtype=np.float32) / 255.0
        preprocessed, _resized, _pad_left, _pad_top = Nudenet.read_image(array, size)
        data = (preprocessed if scale == 1.0 else preprocessed * scale).astype(np.float32)
        output = session.run(None, {input_meta.name: data})[0]
        matrix = np.transpose(np.squeeze(output))
        classes = matrix[:, 4:]
        per_class = classes.max(axis=0)
        top = sorted(
            (
                (
                    Nudenet.CLASSIDS_LABELS_MAPPING.get(int(index), f"class{index}"),
                    round(float(value), 3),
                )
                for index, value in enumerate(per_class)
            ),
            key=lambda item: -item[1],
        )[:5]
        boxes = int((classes.max(axis=1) >= 0.25).sum())
        return round(float(per_class.max()), 3), top, boxes

    for sample in samples:
        print(f"\n{sample.name}")
        for scale, tag in ((1.0, "0..1  "), (255.0, "0..255")):
            maximum, top, boxes = scores_for(sample, scale)
            print(f"  [{tag}] max={maximum:<6} boxes>=.25={boxes:<4} top={top}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
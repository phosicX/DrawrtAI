"""Decide whether nudenet.onnx expects 0..1 or 0..255 float32 input.

The vendored pack feeds 0..1 (its `image_data = img.astype("float32")` line is
dead code, so the tensor keeps whatever range the caller supplied). Upstream
notAI-tech/NudeNet feeds cv2 uint8 -> float32 0..255. If the model is blind at
0..1, that alone explains "zero detections on every image".

Only benign, self-generated images are used.
"""

import glob
import importlib.util
import os
import sys
import types

import numpy as np
import torch
from PIL import Image

VENDOR = r"E:\DeepSeek Harness\DrawrtAI\vendor\ComfyUI-Nudenet"
ONNX_MODEL = r"E:\Comfy-Desktop\ComfyUI-Shared\models\Nudenet\nudenet.onnx"
INPUT_DIR = r"E:\Comfy-Desktop\ComfyUI-Shared\input"
OUTPUT_DIR = r"E:\Comfy-Desktop\ComfyUI-Shared\output"
TEMP_DIR = r"E:\Comfy-Desktop\ComfyUI-Installs\Stable Diffusion\ComfyUI\temp"
WALL = r"C:\Windows\Web\Wallpaper\ThemeA\img20.jpg"

fp = types.ModuleType("folder_paths")
fp.folder_names_and_paths = {}
fp.models_dir = r"E:\Comfy-Desktop\ComfyUI-Shared\models"
fp.supported_pt_extensions = {".pth", ".safetensors"}
fp.get_filename_list = lambda folder: []
sys.modules["folder_paths"] = fp

spec = importlib.util.spec_from_file_location(
    "nudenetpkg", VENDOR + r"\__init__.py", submodule_search_locations=[VENDOR]
)
pkg = importlib.util.module_from_spec(spec)
sys.modules["nudenetpkg"] = pkg
spec.loader.exec_module(pkg)
N = sys.modules["nudenetpkg.Nudenet"]

import onnxruntime  # noqa: E402

sess = onnxruntime.InferenceSession(ONNX_MODEL, providers=["CPUExecutionProvider"])
inp = sess.get_inputs()[0]
SIZE = int(inp.shape[2])


def scores_for(path, scale):
    img = Image.open(path).convert("RGB")
    arr = np.asarray(img, dtype=np.float32) / 255.0
    pre, _rf, _pl, _pt = N.read_image(arr, SIZE)  # returns 0..1 float32
    data = (pre if scale == 1.0 else pre * scale).astype(np.float32)
    out = sess.run(None, {inp.name: data})[0]
    mat = np.transpose(np.squeeze(out))
    classes = mat[:, 4:]
    per_class = classes.max(axis=0)
    top = sorted(
        (
            (N.CLASSIDS_LABELS_MAPPING.get(int(i), f"class{i}"), round(float(v), 3))
            for i, v in enumerate(per_class)
        ),
        key=lambda t: -t[1],
    )[:5]
    boxes = int((classes.max(axis=1) >= 0.25).sum())
    return round(float(per_class.max()), 3), top, boxes


files = []
for d in (TEMP_DIR, OUTPUT_DIR, INPUT_DIR):
    for pat in ("*.png", "*.jpg"):
        files += glob.glob(os.path.join(d, pat))
files = sorted(set(files), key=lambda p: -os.path.getmtime(p))[:5]
files.append(WALL)

for f in files:
    print(f"\n{os.path.basename(f)}")
    for scale, tag in ((1.0, "0..1  "), (255.0, "0..255")):
        mx, top, boxes = scores_for(f, scale)
        print(f"  [{tag}] max={mx:<6} boxes>=.25={boxes:<4} top={top}")
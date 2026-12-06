"""Diagnose whether nudenet.onnx is actually producing detections.

Compares the pack's own preprocessing (read_image: uint8 transpose, no /255)
against a float32 0..1 preprocessing, and dumps raw class scores BEFORE the
0.25 NMS cut, so we can tell "model sees nothing" from "threshold ate it".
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
Nudenet = sys.modules["nudenetpkg.Nudenet"]

import onnxruntime  # noqa: E402

sess = onnxruntime.InferenceSession(ONNX_MODEL, providers=["CPUExecutionProvider"])
inp = sess.get_inputs()[0]
print(f"model input: name={inp.name} shape={inp.shape} type={inp.type}")
print(f"available providers: {onnxruntime.get_available_providers()}")

out_meta = sess.get_outputs()[0]
print(f"model output: name={out_meta.name} shape={out_meta.shape} type={out_meta.type}")


def raw_scores(path, mode):
    img = Image.open(path).convert("RGB")
    arr_u8 = np.asarray(img, dtype=np.uint8)
    pre, rf, pl, pt = Nudenet.read_image(
        np.asarray(img, dtype=np.float32) / 255.0, inp.shape[2]
    )
    if mode == "pack":
        data = pre  # exactly what the pack feeds today (uint8 -> transposed)
    else:
        data = (pre.astype(np.float32) / 255.0)
    data = data.astype(inp.type.replace("tensor(", "").replace(")", ""))
    out = sess.run(None, {inp.name: data})[0]
    flat = np.squeeze(out)
    mat = np.transpose(flat)
    classes = mat[:, 4:]
    per_class_max = classes.max(axis=0)
    order = np.argsort(-per_class_max)[:5]
    top = [
        (Nudenet.CLASSIDS_LABELS_MAPPING.get(int(i), f"class{i}"), round(float(per_class_max[i]), 4))
        for i in order
    ]
    boxes_above = int((classes.max(axis=1) >= 0.25).sum())
    return out.shape, round(float(per_class_max.max()), 4), top, boxes_above


cands = []
for d in (INPUT_DIR, OUTPUT_DIR, TEMP_DIR):
    for pat in ("*.png", "*.jpg", "*.jpeg", "*.webp"):
        cands += glob.glob(os.path.join(d, pat))
cands = sorted(set(cands), key=lambda p: -os.path.getmtime(p))[:8]
print(f"\ncandidates ({len(cands)}):")
for c in cands:
    print("  ", c, os.path.getsize(c), "bytes")

for path in cands:
    for mode in ("pack", "float"):
        try:
            shape, mx, top, n = raw_scores(path, mode)
            print(f"\n{os.path.basename(path)} [{mode}] out={shape} max={mx} boxes>=0.25={n}")
            print(f"    top: {top}")
        except Exception as exc:  # noqa: BLE001
            print(f"\n{os.path.basename(path)} [{mode}] FAILED: {type(exc).__name__}: {exc}")
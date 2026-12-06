r"""Offline check of the vendored ComfyUI-Nudenet patch (no ComfyUI restart needed).

Run with ComfyUI's own python (it has torch / cv2 / onnxruntime / PIL):
    & "E:\Comfy-Desktop\ComfyUI-Installs\Stable Diffusion\ComfyUI\.venv\Scripts\python.exe" tmp\nudenet_verdict_test.py

What it proves:
  1. nudenet_execute() now returns (image, verdicts) with per-image hits.
  2. ApplyNudenet.apply_nudenet() returns the {"ui": {"nudenet_verdict": [json]}, "result": (...)}
     dict that ComfyUI's execution.py turns into /history outputs.
  3. The workflow's label whitelist really means "ids NOT censored".
  4. full_image_overlay actually replaces the frame with censored.jpg (the CENSORED card).
"""

import glob
import importlib.util
import json
import sys
import time
import types

import numpy as np
import torch
from PIL import Image

VENDOR = r"E:\DeepSeek Harness\DrawrtAI\vendor\ComfyUI-Nudenet"
ONNX_MODEL = r"E:\Comfy-Desktop\ComfyUI-Shared\models\Nudenet\nudenet.onnx"
CENSORED_JPG = r"E:\Comfy-Desktop\ComfyUI-Shared\input\censored.jpg"
OUTPUT_DIR = r"E:\Comfy-Desktop\ComfyUI-Shared\output"
TEMP_DIR = r"E:\Comfy-Desktop\ComfyUI-Installs\Stable Diffusion\ComfyUI\temp"

# --- stub folder_paths so the pack can be imported outside ComfyUI -------------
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
ApplyNudenet = Nudenet.ApplyNudenet
NudenetModelLoader = Nudenet.NudenetModelLoader

# --- load the real detector ---------------------------------------------------
import onnxruntime  # noqa: E402

session = onnxruntime.InferenceSession(ONNX_MODEL, providers=["CPUExecutionProvider"])
inp = session.get_inputs()[0]
model = {
    "session": session,
    "input_width": inp.shape[2],
    "input_height": inp.shape[3],
    "input_name": inp.name,
}
print(f"onnx input={inp.name} {inp.shape} providers={session.get_providers()}")


def load_tensor(path):
    img = Image.open(path).convert("RGB")
    arr = np.asarray(img, dtype=np.float32) / 255.0
    return torch.from_numpy(arr).unsqueeze(0)


def newest_png():
    files = glob.glob(OUTPUT_DIR + r"\*.png") + glob.glob(TEMP_DIR + r"\*.png")
    return max(files, key=lambda p: __import__("os").path.getmtime(p))


GEN = newest_png()
gen = load_tensor(GEN)
overlay = load_tensor(CENSORED_JPG)
alpha = torch.zeros((1, 64, 64), dtype=torch.float32)  # JPEG -> ComfyUI LoadImage mask is zeros
censored_ref = np.asarray(Image.open(CENSORED_JPG).convert("RGB"), dtype=np.float32) / 255.0
print(f"source image: {GEN}  shape={tuple(gen.shape)}")

# The label toggles used by both workflows (True = censored):
TRUE_LABELS = [
    "BUTTOCKS_EXPOSED", "FEMALE_BREAST_EXPOSED", "FEMALE_GENITALIA_EXPOSED",
    "MALE_BREAST_EXPOSED", "ANUS_EXPOSED", "MALE_GENITALIA_EXPOSED",
]
# FilteredLabel emits the ids whose toggle is False -> the "do not censor" list.
WHITELIST = [cid for cid, lab in Nudenet.CLASSIDS_LABELS_MAPPING.items() if lab not in TRUE_LABELS]

CASES = [
    ("A: workflow settings (whitelist, min_score=0.3)", WHITELIST, 0.3),
    ("B: force-censor everything (ignored=[], min_score=0.05)", [], 0.05),
    ("C: workflow settings on a 2-image batch", WHITELIST, 0.3),
]

for name, ignored_ids, min_score in CASES:
    batch = gen.repeat(2, 1, 1, 1) if name.startswith("C") else gen
    t0 = time.perf_counter()
    out, verdicts = Nudenet.nudenet_execute(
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
    dt = (time.perf_counter() - t0) * 1000
    out_np = out[0].detach().cpu().numpy()
    mean = [round(float(x), 1) for x in out_np.reshape(-1, 3).mean(axis=0)]
    dist_to_card = float(np.abs(out_np - censored_ref).mean())
    print(f"\n--- {name}  ({dt:.0f} ms, batch={out.shape[0]})")
    print(f"    blocked={[v['blocked'] for v in verdicts]}  max_score={[v['max_score'] for v in verdicts]}")
    print(f"    hits={[[(h['label'], h['score']) for h in v['hits']] for v in verdicts]}")
    print(f"    out mean={mean}  mean|out-censored.jpg|={dist_to_card:.4f} ({'MATCHES CENSORED CARD' if dist_to_card < 0.02 else 'not replaced'})")

# --- the exact object ComfyUI consumes ----------------------------------------
node = ApplyNudenet()
payload = node.apply_nudenet(
    nudenet_model=model,
    image=gen,
    filtered_labels=WHITELIST,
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
print("result:", type(payload["result"]).__name__, len(payload["result"]), payload["result"][0].shape)
verdict = json.loads(payload["ui"]["nudenet_verdict"][0])
print("verdict.schema:", verdict["schema"])
print("verdict.blocked:", verdict["blocked"], "| image_count:", verdict["image_count"], "| min_score:", verdict["min_score"])
print("verdict.ignored_class_ids:", verdict["ignored_class_ids"])
print("verdict.images[0]:", json.dumps(verdict["images"][0], ensure_ascii=False))
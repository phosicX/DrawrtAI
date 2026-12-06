r"""End-to-end check of the DrawrtAI Nudenet patch through a real ComfyUI.

Runs the two repo workflows against http://127.0.0.1:8188 and pulls
`nudenet_verdict` out of /history, i.e. exactly what the backend will consume.

Case 3 forces a hit by censoring FACE_FEMALE at min_score=0.05 so we can prove
the CENSORED card + blocked=True path end to end. Benign prompts only.
"""

import json
import time
import urllib.request
import uuid

BASE = "http://127.0.0.1:8188"
MERGE = r"E:\DeepSeek Harness\DrawrtAI\assets\workflow\[API] Txt2Img (Merge).json"
UNET = r"E:\DeepSeek Harness\DrawrtAI\assets\workflow\[API] Txt2Img (UNet).json"
POS = "1girl, solo, reading a book in a sunlit library, detailed background, masterpiece, best quality"
NEG = "nsfw, nude, gore, text, watermark, lowres, bad anatomy"


def http_json(url, payload=None):
    data = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read())


def run(name, workflow_path, pos_node, neg_node, mutate=None):
    with open(workflow_path, "r", encoding="utf-8") as f:
        wf = json.load(f)
    wf[pos_node]["inputs"]["text"] = POS
    wf[neg_node]["inputs"]["text"] = NEG
    if mutate:
        mutate(wf)
    t0 = time.time()
    resp = http_json(BASE + "/prompt", {"client_id": str(uuid.uuid4()), "prompt": wf})
    pid = resp["prompt_id"]
    print(f"\n=== {name} ===")
    print(f"prompt_id={pid} number={resp.get('number')} node_errors={resp.get('node_errors')}")
    while True:
        hist = http_json(BASE + f"/history/{pid}")
        if hist:
            break
        if time.time() - t0 > 300:
            print("TIMEOUT")
            return
        time.sleep(1)
    elapsed = time.time() - t0
    entry = hist[pid]
    status = entry.get("status", {})
    print(f"wall={elapsed:.1f}s status={status.get('status_str')} completed={status.get('completed')}")
    if status.get("status_str") != "success":
        print("messages:", json.dumps(status.get("messages"), ensure_ascii=False)[:800])
    for node_id, out in entry.get("outputs", {}).items():
        keys = sorted(out.keys())
        verdicts = out.get("nudenet_verdict")
        files = [i.get("filename") for i in out.get("images", [])]
        print(f"  node {node_id}: keys={keys} files={files}")
        if verdicts:
            v = json.loads(verdicts[0])
            print(f"    verdict.blocked={v['blocked']} min_score={v['min_score']} "
                  f"images={[{'blocked': i['blocked'], 'max': i['max_score'],
                              'labels': [h['label'] for h in i['hits']]} for i in v['images']]}")


run("1. Merge / WAI-illustrious (workflow defaults, expect blocked=False)",
    MERGE, "3", "4")


def force_hit(wf):
    wf["8"]["inputs"]["FACE_FEMALE"] = True   # class 1 -> now censored
    wf["9"]["inputs"]["min_score"] = 0.05
    wf["11"]["inputs"]["filename_prefix"] = "drawrtai_e2e_censored"


run("2. Merge / forced hit on FACE_FEMALE (expect blocked=True + CENSORED card)",
    MERGE, "3", "4", force_hit)

run("3. UNet / Anima (expect runs, verdict present)",
    UNET, "5", "6")
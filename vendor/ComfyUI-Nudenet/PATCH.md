# ComfyUI-Nudenet（DrawrtAI fork）

上游：`phuvinh010701/ComfyUI-NudeNet`（基于 notAI-tech/NudeNet 的 ONNX 权重）。
本目录是**我们打补丁后的可提交副本**，是部署源；`scripts/install-nudenet.ps1` 负责把它复制进
ComfyUI 的 `custom_nodes/`。

原版节点只有 `NudenetModelLoader` / `FilterdLabel` / `ApplyNudenet` 三个，`ApplyNudenet`
只返回一张**打过码的图**——检测到的 `{id, score, box}` 在函数内部算完就丢。也就是说调用方
（后端）**无法知道有没有命中**，只能靠像素去猜。这跟 `AGENTS.md §6` 的"L2 主闸必须给出判定"
对不上，所以打了两处补丁。

## 补丁 1：把判定挂到 `/history`（机器可读）

- `nudenet_execute()` 现在额外返回一份 `verdicts` 列表（每张图一条：`blocked` / `max_score` /
  `hits[{label, score, box}]`）。
- `ApplyNudenet.apply_nudenet()` 改为返回 `{"ui": {"nudenet_verdict": ["<json>"]}, "result": (image,)}`。

ComfyUI 的 `execution.py` 对**任何**返回 `{"ui": ...}` 的节点都会记录 ui（`execution.py:575–583`），
并且对**非输出节点**也写进 `ui_outputs`，命中缓存时还会回放。于是后端拿到的 `GET /history/<prompt_id>`
里就有：

```json
"outputs": {
  "9": {
    "nudenet_verdict": [
      "{\"schema\":\"drawrtai.nudenet.verdict/1\",\"blocked\":false,\"image_count\":1,
        \"min_score\":0.3,\"censor_method\":\"image\",
        \"ignored_class_ids\":[0,1,7,8,9,10,11,12,13,15,16,17],
        \"images\":[{\"index\":0,\"blocked\":false,\"max_score\":0.11,
                     \"hits\":[{\"label\":\"FACE_FEMALE\",\"score\":0.11,\"box\":[...]}]}]}"
    ]
  }
}
```

**不需要落 sidecar 文件**，也不需要额外的写文本节点——判定随 history 一起回来，天然和
`prompt_id` 对齐。

> 后端必须把"没有 verdict"当成 `E_REVIEW_DOWN` 处理（fail-closed）：节点被替换、工作流被改、
> ComfyUI 升版都可能让这个字段消失。

## 补丁 2：`min_score` 真的生效（上游 bug）

`postprocess()` 里原来硬编码 `cv2.dnn.NMSBoxes(boxes, scores, 0.25, 0.45)`，而节点的
`min_score` 文档写的是 `0.0–1.0`、默认 `0.2`。结果是**任何小于 0.25 的 `min_score` 都被静默架空**。

实测（本机 6 个模型出的人像）：

| 输入量纲 | 结果 |
|---|---|
| 0–255 | 200+ 框全部饱和到 1.0（输入溢出，错误） |
| **0–1** | 动漫渲染图峰值仅 **0.05–0.23**（`FACE_FEMALE` 0.1–0.23） |

也就是说在 0.25 的硬地板下，**动漫图永远零命中**，而一张纯风景壁纸反而报了
`FEMALE_BREAST_EXPOSED 0.253`（假阳性）。补丁把地板改成 `min_score`，让配置真正可控。

## 语义备忘（不要搞反）

`FilterdLabel` 输出的是**"不打码"的白名单**（布尔为 `False` 的标签才会进这个列表），
`nudenet_execute` 里是 `censored = [d for d in detections if d["id"] not in filtered_labels]`。
所以：**布尔勾 True = 该标签命中就打码**。verdict 里为了不误导，这个列表叫 `ignored_class_ids`。

`full_image_overlay=True` + `censor_method="image"` 时，只要有一处命中，整幅图会被 `censored.jpg`
整张覆盖（`utils.overlay_full_image`）。实测覆盖后与 `censored.jpg` 逐像素一致（平均差 0.0000）——
因为 JPEG 没有 alpha 通道，`LoadImage` 给出的 mask 全 0，合成公式 `bg*0 + fg*1` 正好等于整张替换。

## 回滚

```powershell
Copy-Item "$ComfyRoot\custom_nodes\ComfyUI-Nudenet\Nudenet.py.bak" `
          "$ComfyRoot\custom_nodes\ComfyUI-Nudenet\Nudenet.py"
# 然后重启 ComfyUI
```
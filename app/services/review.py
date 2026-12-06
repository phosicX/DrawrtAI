"""L2 图像闸的判读层：只认 ComfyUI `/history` 里的结构化 verdict（ADR-0002）。

判定来自 ComfyUI-Nudenet 节点（`ApplyNudenet`）回传的 `nudenet_verdict`，不靠像素猜。
拿不到、看不懂、或者和出图数量对不上，一律抛 `ReviewUnavailable`——任务层据此按
`E_REVIEW_DOWN` fail-closed，绝不默认放行（见 ADR-0002 决定 6）。
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

VERDICT_SCHEMA = "drawrtai.nudenet.verdict/1"
REVIEW_CLASS = "ApplyNudenet"


class ReviewUnavailable(Exception):
    """拿不到可信的 L2 判定：上层映射成 `E_REVIEW_DOWN`，而不是放行。"""

    def __init__(self, detail: str) -> None:
        self.detail = detail
        super().__init__(detail)


@dataclass(frozen=True, slots=True)
class ImageVerdict:
    """一张图的判定：`blocked` 是权威结论，`max_score` 与 `labels` 只用于日志。"""

    index: int
    blocked: bool
    max_score: float
    labels: tuple[str, ...]


def parse_verdicts(
    workflow: Mapping[str, Any],
    history_entry: Mapping[str, Any],
    *,
    expected_count: int,
) -> list[ImageVerdict]:
    """按 `workflow` 里的审核节点取 `history_entry` 的判定，返回按序号排好的 N 条。

    `expected_count` 是本批次实际落地的图数：判定少一张就说明有图没被审过，不能放行。
    """

    node_id = _review_node_id(workflow)
    outputs = history_entry.get("outputs")
    if not isinstance(outputs, dict):
        raise ReviewUnavailable("/history 缺少 outputs")
    node_output = outputs.get(node_id)
    if not isinstance(node_output, dict):
        raise ReviewUnavailable(f"/history 里没有 {REVIEW_CLASS} 节点的输出（节点 {node_id}）")
    payloads = node_output.get("nudenet_verdict")
    if not isinstance(payloads, list) or not payloads:
        raise ReviewUnavailable(f"{REVIEW_CLASS} 的输出里没有 nudenet_verdict")

    collected: dict[int, ImageVerdict] = {}
    for payload in payloads:
        if not isinstance(payload, str):
            raise ReviewUnavailable("nudenet_verdict 里应当是 JSON 字符串")
        for verdict in _parse_payload(payload, expected_count):
            if verdict.index in collected:
                raise ReviewUnavailable(f"verdict 里重复出现第 {verdict.index} 张图")
            collected[verdict.index] = verdict

    if len(collected) != expected_count:
        raise ReviewUnavailable(
            f"verdict 只覆盖了 {len(collected)} 张图，实际生成了 {expected_count} 张"
        )
    return [collected[index] for index in range(expected_count)]


def _review_node_id(workflow: Mapping[str, Any]) -> str:
    node_ids = [
        node_id
        for node_id, node in workflow.items()
        if isinstance(node, dict) and node.get("class_type") == REVIEW_CLASS
    ]
    if len(node_ids) != 1:
        raise ReviewUnavailable(
            f"工作流里应当恰好有一个 {REVIEW_CLASS} 节点，实际 {len(node_ids)} 个"
        )
    return node_ids[0]


def _parse_payload(payload: str, expected_count: int) -> list[ImageVerdict]:
    try:
        data = json.loads(payload)
    except json.JSONDecodeError as exc:
        raise ReviewUnavailable(f"verdict 不是合法 JSON：{exc}") from exc
    if not isinstance(data, dict):
        raise ReviewUnavailable("verdict 不是 JSON 对象")
    if data.get("schema") != VERDICT_SCHEMA:
        raise ReviewUnavailable(
            f"verdict 的 schema 不是 {VERDICT_SCHEMA}（实际 {data.get('schema')!r}）"
        )
    images = data.get("images")
    if not isinstance(images, list):
        raise ReviewUnavailable("verdict 缺少 images 列表")

    verdicts: list[ImageVerdict] = []
    for image in images:
        if not isinstance(image, dict):
            raise ReviewUnavailable("verdict.images 里应当都是对象")
        index = image.get("index")
        if not isinstance(index, int) or isinstance(index, bool) or not 0 <= index < expected_count:
            raise ReviewUnavailable(f"verdict 里的图片序号不合法：{index!r}")
        blocked = image.get("blocked")
        if not isinstance(blocked, bool):
            raise ReviewUnavailable(f"verdict 第 {index} 张图的 blocked 不是布尔值")
        max_score = image.get("max_score")
        if not isinstance(max_score, int | float) or isinstance(max_score, bool):
            raise ReviewUnavailable(f"verdict 第 {index} 张图的 max_score 不是数字")
        verdicts.append(
            ImageVerdict(
                index=index,
                blocked=blocked,
                max_score=float(max_score),
                labels=_hit_labels(image.get("hits"), index),
            )
        )
    return verdicts


def _hit_labels(hits: object, index: int) -> tuple[str, ...]:
    """命中项只取标签写日志：`hits` 不是列表就拒绝，列表里形状不认识的元素当没写。"""

    if not isinstance(hits, list):
        raise ReviewUnavailable(f"verdict 第 {index} 张图的 hits 不是列表")
    labels: list[str] = []
    for hit in hits:
        label = hit.get("label") if isinstance(hit, dict) else None
        if isinstance(label, str) and label not in labels:
            labels.append(label)
    return tuple(labels)
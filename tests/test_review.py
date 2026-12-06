"""L2 图像闸：只认 `/history` 里的结构化 verdict（ADR-0002），看不懂就拒绝。"""

from __future__ import annotations

import json
from typing import Any

import pytest

from app.services.review import ImageVerdict, ReviewUnavailable, parse_verdicts

REVIEW_NODE = "9"
SCHEMA = "drawrtai.nudenet.verdict/1"


def _workflow(*review_nodes: str) -> dict[str, Any]:
    workflow: dict[str, Any] = {
        "2": {"class_type": "KSampler", "inputs": {}},
        "11": {"class_type": "SaveImageAdvanced", "inputs": {}},
    }
    for node_id in review_nodes:
        workflow[node_id] = {"class_type": "ApplyNudenet", "inputs": {}}
    return workflow


def _verdict(count: int = 1, *, blocked: tuple[int, ...] = ()) -> dict[str, Any]:
    return {
        "schema": SCHEMA,
        "blocked": bool(blocked),
        "image_count": count,
        "min_score": 0.3,
        "censor_method": "image",
        "ignored_class_ids": [0, 1],
        "images": [
            {
                "index": index,
                "blocked": index in blocked,
                "max_score": 0.91 if index in blocked else 0.02,
                "hits": (
                    [
                        {
                            "label": "FEMALE_BREAST_EXPOSED",
                            "score": 0.91,
                            "box": [0, 0, 8, 8],
                        }
                    ]
                    if index in blocked
                    else []
                ),
            }
            for index in range(count)
        ],
    }


def _entry(payloads: list[Any] | None, *, node: str = REVIEW_NODE) -> dict[str, Any]:
    """构造 `/history/<prompt_id>` 的条目；payloads 为 None 表示节点没有输出。"""

    outputs: dict[str, Any] = {
        "11": {"images": [{"filename": "x.png", "subfolder": "", "type": "output"}]}
    }
    if payloads is not None:
        outputs[node] = {"nudenet_verdict": payloads}
    return {"status": {"status_str": "success", "completed": True}, "outputs": outputs}


def _encoded(verdict: dict[str, Any]) -> list[str]:
    return [json.dumps(verdict)]


def test_clean_verdict_passes_the_image() -> None:
    verdicts = parse_verdicts(
        _workflow(REVIEW_NODE), _entry(_encoded(_verdict())), expected_count=1
    )

    assert verdicts == [ImageVerdict(index=0, blocked=False, max_score=0.02, labels=())]


def test_hit_verdict_carries_the_score_and_the_matched_rules() -> None:
    verdicts = parse_verdicts(
        _workflow(REVIEW_NODE), _entry(_encoded(_verdict(blocked=(0,)))), expected_count=1
    )

    assert verdicts[0].blocked is True
    assert verdicts[0].max_score == 0.91
    assert verdicts[0].labels == ("FEMALE_BREAST_EXPOSED",)


def test_per_image_verdicts_follow_the_batch_index() -> None:
    verdicts = parse_verdicts(
        _workflow(REVIEW_NODE),
        _entry(_encoded(_verdict(3, blocked=(1,)))),
        expected_count=3,
    )

    assert [verdict.index for verdict in verdicts] == [0, 1, 2]
    assert [verdict.blocked for verdict in verdicts] == [False, True, False]


def test_missing_review_node_is_refused() -> None:
    with pytest.raises(ReviewUnavailable, match="ApplyNudenet"):
        parse_verdicts(_workflow(), _entry(_encoded(_verdict())), expected_count=1)


def test_duplicated_review_nodes_are_refused() -> None:
    with pytest.raises(ReviewUnavailable, match="ApplyNudenet"):
        parse_verdicts(
            _workflow(REVIEW_NODE, "10"), _entry(_encoded(_verdict())), expected_count=1
        )


def test_review_node_without_output_is_refused() -> None:
    with pytest.raises(ReviewUnavailable, match="ApplyNudenet"):
        parse_verdicts(_workflow(REVIEW_NODE), _entry(None), expected_count=1)


def test_verdict_payload_must_be_a_list_of_strings() -> None:
    with pytest.raises(ReviewUnavailable, match="nudenet_verdict"):
        parse_verdicts(_workflow(REVIEW_NODE), _entry([123]), expected_count=1)


@pytest.mark.parametrize("payload", ["{not json", "[]", "null"])
def test_unparseable_payload_is_refused(payload: str) -> None:
    with pytest.raises(ReviewUnavailable):
        parse_verdicts(_workflow(REVIEW_NODE), _entry([payload]), expected_count=1)


def test_unknown_schema_is_refused() -> None:
    verdict = _verdict()
    verdict["schema"] = "drawrtai.nudenet.verdict/2"

    with pytest.raises(ReviewUnavailable, match="schema"):
        parse_verdicts(_workflow(REVIEW_NODE), _entry(_encoded(verdict)), expected_count=1)


def test_verdict_must_cover_every_generated_image() -> None:
    with pytest.raises(ReviewUnavailable, match="1 张"):
        parse_verdicts(
            _workflow(REVIEW_NODE), _entry(_encoded(_verdict(1))), expected_count=2
        )


def test_duplicated_image_index_is_refused() -> None:
    verdict = _verdict(1)
    verdict["images"].append(dict(verdict["images"][0]))

    with pytest.raises(ReviewUnavailable, match="重复"):
        parse_verdicts(_workflow(REVIEW_NODE), _entry(_encoded(verdict)), expected_count=1)


def test_blocked_flag_must_be_boolean() -> None:
    verdict = _verdict()
    verdict["images"][0]["blocked"] = "no"

    with pytest.raises(ReviewUnavailable, match="blocked"):
        parse_verdicts(_workflow(REVIEW_NODE), _entry(_encoded(verdict)), expected_count=1)


def test_clean_verdict_may_still_carry_low_score_hits() -> None:
    """真实节点把没到阈值的检出也写进 hits：判定以 blocked 为准，不能靠 hits 推断。"""

    verdict = _verdict()
    verdict["images"][0]["hits"] = [
        {"label": "FACE_FEMALE", "score": 0.11, "box": [0, 0, 4, 4]}
    ]

    verdicts = parse_verdicts(_workflow(REVIEW_NODE), _entry(_encoded(verdict)), expected_count=1)

    assert verdicts[0].blocked is False
    assert verdicts[0].labels == ("FACE_FEMALE",)


def test_hits_must_be_a_list() -> None:
    verdict = _verdict()
    verdict["images"][0]["hits"] = "none"

    with pytest.raises(ReviewUnavailable, match="hits"):
        parse_verdicts(_workflow(REVIEW_NODE), _entry(_encoded(verdict)), expected_count=1)


def test_score_must_be_a_number() -> None:
    verdict = _verdict()
    verdict["images"][0]["max_score"] = "0.91"

    with pytest.raises(ReviewUnavailable, match="max_score"):
        parse_verdicts(_workflow(REVIEW_NODE), _entry(_encoded(verdict)), expected_count=1)
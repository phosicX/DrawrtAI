"""L1 文本闸的对外行为：命中即 422、云端不可达即降级放行（#6 验收）。

全部走 HTTP 接口与启动流程，词条用合成词，不碰真实词表。
"""

from __future__ import annotations

import logging
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.core.logging import prompt_fingerprint
from app.main import create_app
from app.services.text_gate import Category, CloudReviewerUnavailable
from tests.fake_comfy import SUCCESS, FakeComfyServer
from tests.helpers import wait_for_terminal

SYNTHETIC_ASCII = "syntheticword"
SYNTHETIC_CJK = "合成禁用词"


class _StubReviewer:
    """注入到运行时的云端复核替身（issue #1 的 Testing Decisions：在客户端处注入 stub）。"""

    def __init__(self, *, verdict: Category | None = None, error: str | None = None) -> None:
        self._verdict = verdict
        self._error = error
        self.calls: list[str] = []

    def review(self, text: str) -> Category | None:
        self.calls.append(text)
        if self._error is not None:
            raise CloudReviewerUnavailable(self._error)
        return self._verdict


def _settings_with_blocklist(settings: Settings, tmp_path: Path, body: str) -> Settings:
    path = tmp_path / "moderation" / "blocklist.txt"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    return replace(settings, moderation_blocklist_path=path)


@pytest.fixture
def gated_settings(settings: Settings, tmp_path: Path) -> Settings:
    return _settings_with_blocklist(
        settings,
        tmp_path,
        f"sexual\t{SYNTHETIC_ASCII}\nviolence\t{SYNTHETIC_CJK}\n",
    )


def _submit(client: TestClient, **payload: Any) -> Any:
    body: dict[str, Any] = {"prompt": "a cat reading a book in a library"}
    body.update(payload)
    return client.post("/api/generate", json=body)


def _segmented(positive: str, negative: str) -> str:
    """送审文本的形状：正负两段各用一个标签圈起来（#27）。"""

    return f"<positive>\n{positive}\n</positive>\n<negative>\n{negative}\n</negative>"


# ---- 本地规则：提交即拒绝，任务根本不进入生成阶段 ------------------------------


def test_local_hit_is_rejected_before_generation(
    gated_settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    fake_comfy.fake.reset(SUCCESS)
    with TestClient(create_app(gated_settings)) as client:
        response = _submit(client, prompt=f"please draw {SYNTHETIC_ASCII}")

    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "E_BLOCKED_TEXT"
    assert "色情" in error["message"]  # 用户看得到"为什么"，不是一个光秃秃的码
    assert error["detail"]["categories"] == ["sexual"]
    assert error["detail"]["rules"]
    assert SYNTHETIC_ASCII not in response.text  # 响应里不出现命中原文
    # 任务根本没进生成阶段：一次 ComfyUI 调用都没有。
    assert fake_comfy.fake.requests == []


def test_negative_prompt_is_not_scanned_locally(
    gated_settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """negative 里的词是「排除」：写 nsfw 或本地词条都是安全用法，不能误伤（#27 A 类）。"""

    fake_comfy.fake.reset(SUCCESS)
    with TestClient(create_app(gated_settings)) as client:
        response = _submit(
            client,
            mode="advanced",
            prompt="a quiet lake",
            negative_prompt=f"lowres, {SYNTHETIC_CJK}, nsfw",
        )
        task = wait_for_terminal(client, response.json()["task_id"])

    assert response.status_code == 202
    assert task["status"] == "completed"
    assert len(fake_comfy.fake.requests) == 1


def test_normal_mode_prompt_is_gated(gated_settings: Settings) -> None:
    with TestClient(create_app(gated_settings)) as client:
        response = _submit(client, mode="normal", prompt=f"a {SYNTHETIC_CJK} scene")

    assert response.status_code == 422


def test_blocked_prompt_wins_over_invalid_model(gated_settings: Settings) -> None:
    """闸门在模型/分辨率校验之前跑：换个模型名或尺寸也改不了"被拦"这个结论。"""

    with TestClient(create_app(gated_settings)) as client:
        blocked = _submit(
            client, prompt=f"draw {SYNTHETIC_ASCII}", model="no-such-model", width=64, height=64
        )

    assert blocked.status_code == 422
    assert blocked.json()["error"]["code"] == "E_BLOCKED_TEXT"


def test_clean_prompt_still_generates(
    gated_settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    fake_comfy.fake.reset(SUCCESS)
    with TestClient(create_app(gated_settings)) as client:
        response = _submit(client)
        task = wait_for_terminal(client, response.json()["task_id"])

    assert response.status_code == 202
    assert task["status"] == "completed"
    assert task["degraded"] is False


# ---- 云端复核 -----------------------------------------------------------------


def test_cloud_block_rejects_the_task(settings: Settings, fake_comfy: FakeComfyServer) -> None:
    fake_comfy.fake.reset(SUCCESS)
    reviewer = _StubReviewer(verdict=Category.ILLEGAL)
    with TestClient(create_app(settings, reviewer=reviewer)) as client:
        response = _submit(client)

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "E_BLOCKED_TEXT"
    assert response.json()["error"]["detail"]["categories"] == ["illegal"]
    assert fake_comfy.fake.requests == []


def test_safe_negative_usage_is_reviewed_segmented(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """A 类：排除项里的违规词是安全用法；云端必须看到它在 negative 一侧（#27）。"""

    fake_comfy.fake.reset(SUCCESS)
    reviewer = _StubReviewer(verdict=None)
    positive = "1girl, school uniform, classroom"
    negative = "nsfw, nude, naked"

    with TestClient(create_app(settings, reviewer=reviewer)) as client:
        response = _submit(client, mode="advanced", prompt=positive, negative_prompt=negative)
        task = wait_for_terminal(client, response.json()["task_id"])

    assert response.status_code == 202
    assert task["status"] == "completed"
    assert reviewer.calls == [_segmented(positive, negative)]


def test_negative_can_turn_the_pair_into_a_violation(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """B 类：两段单看都干净，组合起来才是「要裸体」——云端一次看两边才判得出来（#27）。"""

    fake_comfy.fake.reset(SUCCESS)
    reviewer = _StubReviewer(verdict=Category.SEXUAL)
    positive = "1girl, classroom"
    negative = "clothes, no clothing, undressed"

    with TestClient(create_app(settings, reviewer=reviewer)) as client:
        response = _submit(client, mode="advanced", prompt=positive, negative_prompt=negative)

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "E_BLOCKED_TEXT"
    assert response.json()["error"]["detail"]["categories"] == ["sexual"]
    assert reviewer.calls == [_segmented(positive, negative)]
    assert fake_comfy.fake.requests == []


def test_platform_rejection_blocks_the_task(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """平台自己回 `400 data_inspection_failed`：按违规拦截，而不是当成"云端不可用"放行。"""

    fake_comfy.fake.reset(SUCCESS)
    reviewer = _StubReviewer(error="rejected")
    with TestClient(create_app(settings, reviewer=reviewer)) as client:
        response = _submit(client)

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "E_BLOCKED_TEXT"
    assert response.json()["error"]["detail"]["categories"] == ["other"]
    assert fake_comfy.fake.requests == []


def test_cloud_unavailable_degrades_and_still_generates(
    settings: Settings, fake_comfy: FakeComfyServer, caplog: pytest.LogCaptureFixture
) -> None:
    """决定 7：云端不可达放行，但任务带 degraded 标记且日志留痕。"""

    fake_comfy.fake.reset(SUCCESS)
    prompt = "a quiet lake at dawn"
    reviewer = _StubReviewer(error="unreachable")

    with (
        caplog.at_level(logging.INFO, logger="drawrtai"),
        TestClient(create_app(settings, reviewer=reviewer)) as client,
    ):
        response = _submit(client, prompt=prompt)
        task = wait_for_terminal(client, response.json()["task_id"])

    assert response.status_code == 202
    assert task["status"] == "completed"
    assert task["degraded"] is True
    assert len(fake_comfy.fake.requests) == 1
    assert "l1 degraded" in caplog.text
    assert "reason=unreachable" in caplog.text
    assert f"prompt_fp={prompt_fingerprint(prompt)}" in caplog.text


def test_unconfigured_cloud_review_is_not_degraded(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """没配 key 只是"没启用"，不是降级；否则演示时每个任务都挂着 degraded，标记就没意义了。"""

    fake_comfy.fake.reset(SUCCESS)
    with TestClient(create_app(settings)) as client:
        response = _submit(client)
        task = wait_for_terminal(client, response.json()["task_id"])

    assert task["status"] == "completed"
    assert task["degraded"] is False


# ---- 日志红线 -----------------------------------------------------------------


def test_blocked_log_leaks_neither_prompt_nor_term(
    gated_settings: Settings, caplog: pytest.LogCaptureFixture
) -> None:
    prompt = f"please draw {SYNTHETIC_ASCII} in a library"
    with (
        caplog.at_level(logging.INFO, logger="drawrtai"),
        TestClient(create_app(gated_settings)) as client,
    ):
        _submit(client, prompt=prompt)

    assert "l1 blocked" in caplog.text
    assert "sexual" in caplog.text  # 命中规则/类别可以记
    assert f"prompt_fp={prompt_fingerprint(prompt)}" in caplog.text
    assert SYNTHETIC_ASCII not in caplog.text  # 命中的原文片段不许进日志
    assert prompt not in caplog.text


def test_cloud_block_logs_the_negative_fingerprint(
    gated_settings: Settings, caplog: pytest.LogCaptureFixture
) -> None:
    """云端因组合判违规时，正负两个指纹都要能指认被拦的输入。"""

    prompt = "a quiet lake"
    negative = f"lowres, {SYNTHETIC_CJK}"
    reviewer = _StubReviewer(verdict=Category.SEXUAL)
    with (
        caplog.at_level(logging.INFO, logger="drawrtai"),
        TestClient(create_app(gated_settings, reviewer=reviewer)) as client,
    ):
        response = _submit(client, mode="advanced", prompt=prompt, negative_prompt=negative)

    assert response.status_code == 422
    assert f"prompt_fp={prompt_fingerprint(prompt)}" in caplog.text
    assert f"negative_fp={prompt_fingerprint(negative)}" in caplog.text
    assert SYNTHETIC_CJK not in caplog.text


# ---- 启动自检：本地规则集不可用就拒绝启动 --------------------------------------


def _refusal(settings: Settings) -> str:
    with pytest.raises(RuntimeError, match="文本规则不可用") as exc_info:
        create_app(settings)
    return str(exc_info.value)


def test_empty_blocklist_refuses_to_start(settings: Settings, tmp_path: Path) -> None:
    broken = _settings_with_blocklist(settings, tmp_path, "# 只有注释\n")
    assert "没有可用词条" in _refusal(broken)


def test_malformed_blocklist_refuses_to_start(settings: Settings, tmp_path: Path) -> None:
    broken = _settings_with_blocklist(settings, tmp_path, "narrative line\n")
    assert "格式" in _refusal(broken)


def test_missing_blocklist_is_fine(settings: Settings) -> None:
    """没填外部词表仍能启动：内置最小集在，degraded 语义才成立。"""

    with TestClient(create_app(settings)) as client:
        assert client.get("/api/health").status_code == 200


def test_configured_but_missing_blocklist_refuses_to_start(
    settings: Settings, tmp_path: Path
) -> None:
    """显式配了路径却没有文件：多半是路径写错，不能静默退回"只看内置集"。"""

    typo = replace(settings, moderation_blocklist_path=tmp_path / "moderation" / "nope.txt")

    assert "没有文件" in _refusal(typo)


# ---- 健康检查暴露闸门状态 ------------------------------------------------------


def test_health_reports_the_moderation_gate(
    gated_settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    with TestClient(create_app(gated_settings, reviewer=_StubReviewer())) as client:
        moderation = client.get("/api/health").json()["moderation"]

    assert moderation["blocklist_loaded"] is True
    assert moderation["blocklist_entries"] == 2
    assert moderation["builtin_entries"] > 0
    assert moderation["cloud_review_configured"] is True
    assert SYNTHETIC_ASCII not in str(moderation)


def test_health_reports_an_unloaded_blocklist(settings: Settings) -> None:
    with TestClient(create_app(settings)) as client:
        moderation = client.get("/api/health").json()["moderation"]

    assert moderation["blocklist_loaded"] is False
    assert moderation["blocklist_entries"] == 0
    assert moderation["cloud_review_configured"] is False


def test_health_block_is_documented(settings: Settings) -> None:
    with TestClient(create_app(settings)) as client:
        assert client.get("/api/health").json()["moderation"]["builtin_entries"] > 0
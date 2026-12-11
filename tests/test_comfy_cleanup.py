"""任务结束后清掉 ComfyUI 侧产物（#10）。

清理的判据在**外部**：假 ComfyUI 真的往一个临时 output 目录写图，后端清完之后那里应当为空；
`/history` 条目也要删掉（它带着提示词明文）。三种结局——通过 / 命中 / 失败——一个都不许剩。

清理是 best-effort：删不掉只能记 warning，用户已经拿到的图不能因此变成 500/410。
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import replace
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings
from tests.fake_comfy import HIT, SUCCESS, VERDICT_MISSING, FakeComfyServer
from tests.helpers import make_client, wait_for_terminal, wait_until


def _submit(client: TestClient) -> str:
    response = client.post(
        "/api/generate",
        json={
            "mode": "advanced",
            "prompt": "a cat reading a book in a library",
            "negative_prompt": "nsfw",
        },
    )
    assert response.status_code == 202, response.text
    return str(response.json()["task_id"])


@pytest.fixture
def cleanup_env(
    tmp_path: Path, fake_comfy: FakeComfyServer, settings: Settings
) -> tuple[TestClient, FakeComfyServer, Path]:
    """把 ComfyUI 的 output 目录指到临时目录，并让假服务真的往里写图。"""

    output_dir = tmp_path / "comfy-output"
    output_dir.mkdir()
    fake_comfy.fake.output_dir = output_dir
    configured = replace(settings, comfy_output_dir=output_dir)
    with make_client(configured) as client:
        yield client, fake_comfy, output_dir


def _files_under(root: Path) -> list[str]:
    return sorted(path.name for path in root.rglob("*") if path.is_file())


def _wait_for_cleanup(fake_comfy: FakeComfyServer, prompt_id: str) -> None:
    wait_until(lambda: prompt_id in fake_comfy.fake.history_deletes)


def _only_prompt_id(fake_comfy: FakeComfyServer) -> str:
    prompt_ids = fake_comfy.fake.prompt_ids
    assert len(prompt_ids) == 1, prompt_ids
    return prompt_ids[0]


def test_completed_task_leaves_no_comfy_artifacts(
    cleanup_env: tuple[TestClient, FakeComfyServer, Path],
) -> None:
    client, fake_comfy, output_dir = cleanup_env
    fake_comfy.fake.reset(SUCCESS)

    task_id = _submit(client)
    task = wait_for_terminal(client, task_id)

    assert task["status"] == "completed"
    prompt_id = _only_prompt_id(fake_comfy)
    _wait_for_cleanup(fake_comfy, prompt_id)
    assert _files_under(output_dir) == []

    # 清理只发生在 ComfyUI 侧：用户该拿到的那份还在，取图不受影响。
    assert client.get(task["images"][0]["url"]).status_code == 200
    assert client.get(task["images"][0]["download_url"]).status_code == 200


def test_blocked_task_leaves_no_comfy_artifacts(
    cleanup_env: tuple[TestClient, FakeComfyServer, Path],
) -> None:
    client, fake_comfy, output_dir = cleanup_env
    fake_comfy.fake.reset(HIT)

    task = wait_for_terminal(client, _submit(client))

    assert task["status"] == "blocked"
    prompt_id = _only_prompt_id(fake_comfy)
    _wait_for_cleanup(fake_comfy, prompt_id)
    # 命中也要清：ComfyUI 侧照样生成过（只是被 CENSORED 卡替换），残渣一样不许留。
    assert _files_under(output_dir) == []


def test_failed_task_leaves_no_comfy_artifacts(
    cleanup_env: tuple[TestClient, FakeComfyServer, Path],
) -> None:
    client, fake_comfy, output_dir = cleanup_env
    fake_comfy.fake.reset(VERDICT_MISSING)

    task = wait_for_terminal(client, _submit(client))

    assert task["status"] == "failed"
    assert task["error"]["code"] == "E_REVIEW_DOWN"
    prompt_id = _only_prompt_id(fake_comfy)
    _wait_for_cleanup(fake_comfy, prompt_id)
    assert _files_under(output_dir) == []


def test_a_failed_unlink_only_warns_and_keeps_the_delivery(
    cleanup_env: tuple[TestClient, FakeComfyServer, Path],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """清理失败只降级为日志告警：任务照常 completed，取图照常 200。"""

    client, fake_comfy, output_dir = cleanup_env
    fixed = uuid.UUID("0123456789abcdef0123456789abcdef")
    monkeypatch.setattr("app.services.queue.uuid.uuid4", lambda: fixed)
    fake_comfy.fake.reset(SUCCESS)
    # 把任务卡在"生成中"，好让我们在清理发生之前放一个删不掉的东西进 output 目录。
    fake_comfy.fake.hold()

    with caplog.at_level(logging.WARNING, logger="drawrtai"):
        task_id = _submit(client)
        # 目录（不是文件）不能被 unlink：所有平台上都抛 OSError，模拟删除失败。
        (output_dir / f"drawrtai_{task_id}_00001_.png").mkdir()
        fake_comfy.fake.release()
        task = wait_for_terminal(client, task_id)
        wait_until(lambda: "comfy cleanup degraded" in caplog.text)

    assert task["status"] == "completed"
    assert client.get(task["images"][0]["url"]).status_code == 200
    assert "comfy cleanup degraded" in caplog.text
    assert task_id in caplog.text


def test_missing_output_dir_is_a_warning_not_a_failed_task(
    tmp_path: Path,
    fake_comfy: FakeComfyServer,
    settings: Settings,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """配了 COMFY_OUTPUT_DIR 但路径写错：清理降级为 warning，任务照常交付。"""

    configured = replace(settings, comfy_output_dir=tmp_path / "does-not-exist")
    with (
        caplog.at_level(logging.WARNING, logger="drawrtai"),
        make_client(configured) as client,
    ):
        fake_comfy.fake.reset(SUCCESS)
        task = wait_for_terminal(client, _submit(client))
        wait_until(lambda: "comfy cleanup degraded" in caplog.text)
        # 交付不受清理降级影响：取图仍是 200（客户端在 app 生命周期内才拿得到图）。
        assert task["status"] == "completed"
        assert client.get(task["images"][0]["url"]).status_code == 200

    assert "comfy cleanup output dir missing" in caplog.text


def test_history_delete_failure_does_not_block_the_delivery(
    cleanup_env: tuple[TestClient, FakeComfyServer, Path],
    caplog: pytest.LogCaptureFixture,
) -> None:
    client, fake_comfy, output_dir = cleanup_env
    fake_comfy.fake.reset(SUCCESS)
    fake_comfy.fake.history_delete_status = 503

    with caplog.at_level(logging.WARNING, logger="drawrtai"):
        task = wait_for_terminal(client, _submit(client))
        wait_until(lambda: "comfy cleanup degraded" in caplog.text)

    assert task["status"] == "completed"
    # 文件清掉了；只有 history 那一步失败，且只留下警告。
    assert _files_under(output_dir) == []
    assert client.get(task["images"][0]["url"]).status_code == 200
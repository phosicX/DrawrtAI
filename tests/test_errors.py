"""错误码单一来源：枚举、规格表、HTTP 端点与契约文档必须完全一致（v0.3 共 15 码）。"""

from __future__ import annotations

import logging
import re
from dataclasses import replace
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.core.config import REPO_ROOT, Settings
from app.core.errors import ERROR_SPECS, ApiError, ErrorCode, catalogue
from app.services.workflow import WorkflowTemplateError
from tests.helpers import make_client, wait_for_terminal

# 期望值来自 issue #1 的 Implementation Decisions，不来自实现本身。
EXPECTED_HTTP_STATUS: dict[str, int] = {
    "E_BAD_REQUEST": 400,
    "E_BLOCKED_TEXT": 422,
    "E_QUEUE_FULL": 429,
    "E_COMFY_DOWN": 503,
    "E_REVIEW_DOWN": 503,
    "E_LLM_TIMEOUT": 504,
    "E_IMAGE_GONE": 410,
    # v0.2（#47，ADR-0006 §2）：账号与会话
    "E_AUTH_REQUIRED": 401,
    "E_LOGIN_FAILED": 401,
    "E_ACCOUNT_FROZEN": 403,
    "E_FORBIDDEN": 403,
    "E_NOT_FOUND": 404,
    "E_EMAIL_TAKEN": 409,
    # v0.3（#69，docs/plans/v0.3-plan.md §3）：资产配额与投稿配额
    "E_ASSET_FULL": 409,
    "E_SUBMIT_LIMIT": 409,
}


def test_exactly_the_fifteen_codes_exist() -> None:
    """v0.3：v0.2 十三码 + `E_ASSET_FULL` / `E_SUBMIT_LIMIT`（docs/plans/v0.3-plan.md §3）。"""

    assert sorted(code.value for code in ErrorCode) == sorted(EXPECTED_HTTP_STATUS)
    assert len(ERROR_SPECS) == 15


def test_every_code_has_specs() -> None:
    assert set(ERROR_SPECS) == set(ErrorCode)
    assert all(spec.message for spec in ERROR_SPECS.values())


@pytest.mark.parametrize(("code", "http_status"), sorted(EXPECTED_HTTP_STATUS.items()))
def test_http_status_table(code: str, http_status: int) -> None:
    assert ERROR_SPECS[ErrorCode(code)].http_status == http_status


def test_catalogue_is_complete_and_sorted() -> None:
    items = catalogue()
    assert [item["code"] for item in items] == sorted(EXPECTED_HTTP_STATUS)
    assert {item["code"]: item["http_status"] for item in items} == EXPECTED_HTTP_STATUS


def test_errors_endpoint_serves_the_single_source(client) -> None:
    response = client.get("/api/errors")
    assert response.status_code == 200
    payload = response.json()
    assert {item["code"]: item["http_status"] for item in payload["errors"]} == EXPECTED_HTTP_STATUS
    assert all(item["message"] for item in payload["errors"])


def test_api_error_payload_shape_is_stable() -> None:
    assert ApiError(ErrorCode.E_QUEUE_FULL).to_payload() == {
        "error": {"code": "E_QUEUE_FULL", "message": "队列已满，请稍后再试"}
    }
    assert ApiError(ErrorCode.E_BAD_REQUEST, detail={"field": "prompt"}).to_payload() == {
        "error": {
            "code": "E_BAD_REQUEST",
            "message": "请求参数不合法",
            "detail": {"field": "prompt"},
        }
    }


def test_contract_document_lists_the_same_codes() -> None:
    doc = (REPO_ROOT / "docs" / "api.md").read_text(encoding="utf-8")
    rows = re.findall(r"^\| `(E_[A-Z_]+)` \| (\d{3}) \|", doc, flags=re.MULTILINE)
    assert dict(rows) == {code: str(status) for code, status in EXPECTED_HTTP_STATUS.items()}


def test_contract_document_points_internal_errors_to_adr_0004() -> None:
    """ADR-0004：v0.1 的八个业务码不变（v0.2 新增 6 个），内部错误由 E_COMFY_DOWN 兜底。

    契约表必须指向这篇 ADR。
    """

    doc = (REPO_ROOT / "docs" / "api.md").read_text(encoding="utf-8")
    comfy_row = next(
        line for line in doc.splitlines() if line.startswith("| `E_COMFY_DOWN` |")
    )
    assert "内部错误" in comfy_row
    assert "ADR-0004" in comfy_row

    adr = REPO_ROOT / "docs" / "adr" / "0004-internal-errors-use-comfy-down.md"
    assert adr.is_file()


def _generate_and_wait(client: TestClient, *, timeout: float = 10.0) -> tuple[dict, str]:
    """提交一个最简任务并轮询到终态，返回任务 JSON 与任务号。"""

    submitted = client.post("/api/generate", json={"prompt": "x"})
    assert submitted.status_code == 202, submitted.text
    task_id = submitted.json()["task_id"]
    return wait_for_terminal(client, task_id, timeout), task_id


def test_unexpected_service_error_returns_stable_json(
    settings: Settings, monkeypatch, caplog
) -> None:
    """ADR-0004：未预期异常落成 E_COMFY_DOWN，堆栈只进日志、不进响应体。"""

    def boom(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("boom")

    with (
        caplog.at_level(logging.ERROR, logger="drawrtai"),
        make_client(settings, raise_server_exceptions=False) as client,
    ):
        monkeypatch.setattr(client.app.state.runtime.tasks, "submit", boom)
        response = client.post("/api/generate", json={"prompt": "x"})

    assert response.status_code == 503
    assert response.json() == {
        "error": {"code": "E_COMFY_DOWN", "message": "服务内部错误，请稍后重试"}
    }
    # 客户端拿不到内部细节；排查靠服务端日志里的请求位置与异常类型。
    assert "boom" not in response.text
    assert "unhandled error at POST /api/generate: RuntimeError" in caplog.text


def test_unexpected_worker_error_fails_task_as_comfy_down(
    settings: Settings, monkeypatch, caplog
) -> None:
    """ADR-0004：worker 意外异常 → 任务 failed + E_COMFY_DOWN；堆栈只进日志。"""

    def boom(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("internal secret")

    monkeypatch.setattr("app.services.queue.build_workflow", boom)

    with (
        caplog.at_level(logging.ERROR, logger="drawrtai"),
        make_client(settings) as client,
    ):
        task, task_id = _generate_and_wait(client)

    assert task["status"] == "failed"
    assert task["error"] == {"code": "E_COMFY_DOWN", "message": "生成失败，请稍后重试"}
    # 异常消息与堆栈只出现在日志，不在 API 响应里。
    assert "internal secret" not in str(task)
    assert f"task failed unexpectedly id={task_id}" in caplog.text
    assert "RuntimeError" in caplog.text


def test_disk_failure_fails_task_as_comfy_down(settings: Settings, tmp_path: Path) -> None:
    """ADR-0004：图片落盘 OSError → 任务 failed + E_COMFY_DOWN，异常文本只进日志。"""

    # 让任务目录的父路径是一个普通文件：落盘必然抛 OSError，不需要打桩私有方法。
    occupied_path = tmp_path / "not-a-directory"
    occupied_path.write_text("occupied", encoding="utf-8")

    with make_client(replace(settings, data_dir=occupied_path)) as client:
        task, _ = _generate_and_wait(client)

    assert task["status"] == "failed"
    assert task["error"] == {"code": "E_COMFY_DOWN", "message": "图片落盘失败"}
    assert "not-a-directory" not in str(task)


def test_template_error_fails_task_as_comfy_down(settings: Settings, monkeypatch) -> None:
    """ADR-0004：运行期工作流模板错误 → 任务 failed + E_COMFY_DOWN，原因只进日志。"""

    def boom(*_args: object, **_kwargs: object) -> None:
        raise WorkflowTemplateError("missing node")

    monkeypatch.setattr("app.services.queue.build_workflow", boom)

    with make_client(settings) as client:
        task, _ = _generate_and_wait(client)

    assert task["status"] == "failed"
    assert task["error"] == {"code": "E_COMFY_DOWN", "message": "工作流模板不可用"}
    assert "missing node" not in str(task)
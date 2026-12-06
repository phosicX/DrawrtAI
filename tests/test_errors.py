"""八码单一来源：枚举、规格表、HTTP 端点与契约文档必须完全一致。"""

from __future__ import annotations

import re

import pytest
from fastapi.testclient import TestClient

from app.core.config import REPO_ROOT, Settings
from app.core.errors import ERROR_SPECS, ApiError, ErrorCode, catalogue
from app.main import create_app
from app.models.api import GenerateRequest

# 期望值来自 issue #1 的 Implementation Decisions，不来自实现本身。
EXPECTED_HTTP_STATUS: dict[str, int] = {
    "E_BAD_REQUEST": 400,
    "E_BLOCKED_TEXT": 422,
    "E_BLOCKED_IMG": 422,
    "E_QUEUE_FULL": 429,
    "E_COMFY_DOWN": 503,
    "E_REVIEW_DOWN": 503,
    "E_LLM_TIMEOUT": 504,
    "E_IMAGE_GONE": 410,
}


def test_exactly_the_eight_codes_exist() -> None:
    assert sorted(code.value for code in ErrorCode) == sorted(EXPECTED_HTTP_STATUS)
    assert len(ERROR_SPECS) == 8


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


def test_unexpected_service_error_returns_stable_json(settings: Settings, monkeypatch) -> None:
    """§5：不许裸抛 500；未预期异常也要落成八码之一（八码里没有内部错误，用 E_COMFY_DOWN）。"""

    app = create_app(settings)

    def boom(_request: GenerateRequest) -> None:
        raise RuntimeError("boom")

    with TestClient(app, raise_server_exceptions=False) as client:
        monkeypatch.setattr(client.app.state.runtime.tasks, "submit", boom)
        response = client.post("/api/generate", json={"prompt": "x"})

    assert response.status_code == 503
    assert response.json() == {
        "error": {"code": "E_COMFY_DOWN", "message": "服务内部错误，请稍后重试"}
    }
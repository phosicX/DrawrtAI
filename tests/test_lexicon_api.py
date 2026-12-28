"""词库存储 / CRUD API（#105）：公开读、管理员写、审计与词库版本。"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.config import Settings
from app.db.models import AppUser, LexiconMeta, LexiconTag
from tests.helpers import (
    TEST_EMAIL,
    error_code,
    freeze_user,
    make_client,
    promote_to_admin,
)

SYNTHETIC_BLOCKED_ASCII = "syntheticblockedterm"
SYNTHETIC_BLOCKED_CJK = "合成禁用词"


@pytest.fixture
def gated_settings(settings: Settings, tmp_path: Path) -> Settings:
    """用合成词临时外部词表驱动本地闸；测试代码不出现真实违禁词。"""

    path = tmp_path / "moderation" / "blocklist.txt"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f"sexual\t{SYNTHETIC_BLOCKED_ASCII}\nviolence\t{SYNTHETIC_BLOCKED_CJK}\n",
        encoding="utf-8",
    )
    return replace(settings, moderation_blocklist_path=path)


@pytest.fixture
def gated_client(gated_settings: Settings) -> Iterator[TestClient]:
    with make_client(gated_settings) as client:
        yield client


@pytest.fixture
def gated_anon_client(gated_settings: Settings) -> Iterator[TestClient]:
    with make_client(gated_settings, login=False) as client:
        yield client


def test_anonymous_can_list_an_empty_lexicon(anon_client: TestClient) -> None:
    response = anon_client.get("/api/lexicon/tags")

    assert response.status_code == 200, response.text
    assert response.json() == {"version": 0, "tags": []}


def test_write_endpoints_require_an_active_admin(
    client: TestClient, anon_client: TestClient
) -> None:
    payload = {"category": "style", "en": "syntheticstyle", "zh": "合成风格"}
    path = "/api/lexicon/tags/syntheticstyle"

    for response in (
        anon_client.post("/api/lexicon/tags", json=payload),
        anon_client.patch(path, json={"zh": "新的释义"}),
        anon_client.delete(path),
    ):
        assert response.status_code == 401
        assert error_code(response) == "E_AUTH_REQUIRED"

    for response in (
        client.post("/api/lexicon/tags", json=payload),
        client.patch(path, json={"zh": "新的释义"}),
        client.delete(path),
    ):
        assert response.status_code == 403
        assert error_code(response) == "E_FORBIDDEN"

    promote_to_admin(client)
    freeze_user(client, TEST_EMAIL)
    frozen = client.post("/api/lexicon/tags", json=payload)
    assert frozen.status_code == 403
    assert error_code(frozen) == "E_ACCOUNT_FROZEN"


def test_admin_create_returns_the_tag_and_public_list_shows_it(
    client: TestClient, anon_client: TestClient
) -> None:
    promote_to_admin(client)
    admin = client.get("/api/auth/me").json()["user"]

    response = client.post(
        "/api/lexicon/tags",
        json={"category": "style", "en": "  Synthetic Style  ", "zh": "  合成风格  "},
    )

    assert response.status_code == 201, response.text
    assert response.json() == {
        "tag": {
            "id": "synthetic_style",
            "category": "style",
            "en": "Synthetic Style",
            "zh": "合成风格",
            "aliases_zh": [],
        }
    }
    listed = anon_client.get("/api/lexicon/tags")
    assert listed.status_code == 200
    assert listed.json() == {
        "version": 1,
        "tags": [
            {
                "id": "synthetic_style",
                "category": "style",
                "en": "Synthetic Style",
                "zh": "合成风格",
                "aliases_zh": [],
            }
        ],
    }

    with client.app.state.runtime.db.session_factory() as session:
        row = session.get(LexiconTag, "synthetic_style")
        meta = session.get(LexiconMeta, 1)
        assert row is not None
        assert row.created_by == admin["id"]
        assert row.created_by_nickname == admin["nickname"]
        assert row.updated_by == admin["id"]
        assert row.updated_by_nickname == admin["nickname"]
        assert row.created_at is not None
        assert row.updated_at is not None
        assert row.deleted_at is None
        assert row.deleted_by is None
        assert row.deleted_by_nickname is None
        assert meta is not None and meta.version == 1
        assert session.scalars(select(LexiconTag)).one() is row


def test_admin_patch_keeps_the_id_and_updates_audit(
    client: TestClient, anon_client: TestClient
) -> None:
    promote_to_admin(client)
    admin = client.get("/api/auth/me").json()["user"]
    created = client.post(
        "/api/lexicon/tags",
        json={"category": "style", "en": "Alpha Term", "zh": "甲"},
    )
    assert created.status_code == 201, created.text
    tag_id = created.json()["tag"]["id"]
    with client.app.state.runtime.db.session_factory() as session:
        before = session.get(LexiconTag, tag_id)
        assert before is not None
        created_at = before.created_at

    response = client.patch(
        f"/api/lexicon/tags/{tag_id}",
        json={"category": "artist", "en": "Beta Term", "zh": " 乙 "},
    )

    assert response.status_code == 200, response.text
    assert response.json() == {
        "tag": {
            "id": tag_id,
            "category": "artist",
            "en": "Beta Term",
            "zh": "乙",
            "aliases_zh": [],
        }
    }
    with client.app.state.runtime.db.session_factory() as session:
        row = session.get(LexiconTag, tag_id)
        meta = session.get(LexiconMeta, 1)
        assert row is not None
        assert row.id == tag_id
        assert row.created_at == created_at
        assert row.created_by == admin["id"]
        assert row.created_by_nickname == admin["nickname"]
        assert row.updated_by == admin["id"]
        assert row.updated_by_nickname == admin["nickname"]
        assert meta is not None and meta.version == 2
    assert anon_client.get("/api/lexicon/tags").json()["version"] == 2


def test_patch_rejects_empty_null_unknown_and_duplicate_fields(
    gated_client: TestClient,
) -> None:
    client = gated_client
    promote_to_admin(client)
    alpha = client.post(
        "/api/lexicon/tags",
        json={"category": "style", "en": "Alpha Term", "zh": "甲"},
    ).json()["tag"]
    client.post(
        "/api/lexicon/tags",
        json={"category": "style", "en": "Beta Term", "zh": "乙"},
    )
    path = f"/api/lexicon/tags/{alpha['id']}"

    for body in (
        {},
        {"en": None},
        {"aliases_zh": []},
        {"en": "   "},
        {"en": "beta term"},
        {"category": "not-a-category"},
        {"zh": SYNTHETIC_BLOCKED_CJK},
    ):
        response = client.patch(path, json=body)
        assert response.status_code == 400, (body, response.text)
        assert error_code(response) == "E_BAD_REQUEST"

    missing = client.patch("/api/lexicon/tags/no_such_tag", json={"zh": "缺失"})
    assert missing.status_code == 404
    assert error_code(missing) == "E_NOT_FOUND"
    assert client.get("/api/lexicon/tags").json()["version"] == 2


def test_soft_delete_hides_the_tag_but_keeps_its_audit_row(
    client: TestClient, anon_client: TestClient
) -> None:
    promote_to_admin(client)
    admin = client.get("/api/auth/me").json()["user"]
    created = client.post(
        "/api/lexicon/tags",
        json={"category": "style", "en": "Delete Me", "zh": "待删"},
    )
    assert created.status_code == 201, created.text
    tag_id = created.json()["tag"]["id"]

    response = client.delete(f"/api/lexicon/tags/{tag_id}")
    assert response.status_code == 204, response.text
    listed = anon_client.get("/api/lexicon/tags")
    assert listed.status_code == 200
    assert listed.json() == {"version": 2, "tags": []}
    with client.app.state.runtime.db.session_factory() as session:
        row = session.get(LexiconTag, tag_id)
        assert row is not None
        assert row.deleted_at is not None
        assert row.deleted_by == admin["id"]
        assert row.deleted_by_nickname == admin["nickname"]
        assert row.updated_by == admin["id"]
        assert row.updated_by_nickname == admin["nickname"]
        assert row.en == "Delete Me"
        assert row.deleted_at is not None
    assert client.patch(f"/api/lexicon/tags/{tag_id}", json={"zh": "复活"}).status_code == 404
    again = client.delete(f"/api/lexicon/tags/{tag_id}")
    assert again.status_code == 404
    assert error_code(again) == "E_NOT_FOUND"
    duplicate = client.post(
        "/api/lexicon/tags",
        json={"category": "style", "en": "delete me", "zh": "重名"},
    )
    assert duplicate.status_code == 400
    assert error_code(duplicate) == "E_BAD_REQUEST"


def test_create_validation_and_local_text_gate_leave_no_rows(
    gated_client: TestClient, gated_anon_client: TestClient
) -> None:
    client = gated_client
    anon_client = gated_anon_client
    promote_to_admin(client)
    valid = {"category": "style", "en": "Synthetic Good", "zh": "合成好词"}
    for payload in (
        {**valid, "en": "   "},
        {**valid, "zh": "   "},
        {**valid, "category": "unknown"},
        {**valid, "en": SYNTHETIC_BLOCKED_ASCII},
        {**valid, "zh": SYNTHETIC_BLOCKED_CJK},
        {**valid, "aliases_zh": ["别名"]},
        {**valid, "en": "x" * 201},
    ):
        response = client.post("/api/lexicon/tags", json=payload)
        assert response.status_code == 400, (payload, response.text)
        assert error_code(response) == "E_BAD_REQUEST"

    created = client.post("/api/lexicon/tags", json=valid)
    assert created.status_code == 201, created.text
    duplicate = client.post(
        "/api/lexicon/tags",
        json={**valid, "en": "synthetic good", "zh": "另一个"},
    )
    assert duplicate.status_code == 400
    assert error_code(duplicate) == "E_BAD_REQUEST"
    body = anon_client.get("/api/lexicon/tags").json()
    assert body["version"] == 1
    assert [tag["en"] for tag in body["tags"]] == ["Synthetic Good"]


def test_length_cap_is_applied_after_trimming(client: TestClient) -> None:
    promote_to_admin(client)
    padded = client.post(
        "/api/lexicon/tags",
        json={"category": "style", "en": f"  {'x' * 200}  ", "zh": f" {'合' * 200} "},
    )
    assert padded.status_code == 201, padded.text
    assert padded.json()["tag"]["en"] == "x" * 200
    assert padded.json()["tag"]["zh"] == "合" * 200
    too_long = client.post(
        "/api/lexicon/tags",
        json={"category": "style", "en": "y" * 201, "zh": "合成"},
    )
    assert too_long.status_code == 400
    assert error_code(too_long) == "E_BAD_REQUEST"


def test_lexicon_writes_use_only_the_local_text_gate(gated_settings: Settings) -> None:
    calls: list[str] = []

    class _NeverReviewer:
        def review(self, text: str) -> None:
            calls.append(text)
            return None

    with make_client(gated_settings, reviewer=_NeverReviewer()) as client:
        promote_to_admin(client)
        safe = client.post(
            "/api/lexicon/tags",
            json={"category": "style", "en": "Synthetic Good", "zh": "合成好词"},
        )
        blocked = client.post(
            "/api/lexicon/tags",
            json={"category": "style", "en": SYNTHETIC_BLOCKED_ASCII, "zh": "合成禁用"},
        )

    assert safe.status_code == 201, safe.text
    assert blocked.status_code == 400
    assert calls == []


def test_slug_collision_gets_a_suffix_and_edit_does_not_change_id(
    client: TestClient,
) -> None:
    promote_to_admin(client)
    ids: list[str] = []
    for en in ("Foo Bar!", "foo-bar", "foo_bar"):
        response = client.post(
            "/api/lexicon/tags",
            json={"category": "style", "en": en, "zh": "合成"},
        )
        assert response.status_code == 201, response.text
        ids.append(response.json()["tag"]["id"])
    assert ids == ["foo_bar", "foo_bar_2", "foo_bar_3"]

    changed = client.patch(f"/api/lexicon/tags/{ids[0]}", json={"en": "Brand New"})
    assert changed.status_code == 200, changed.text
    assert changed.json()["tag"]["id"] == "foo_bar"
    assert changed.json()["tag"]["en"] == "Brand New"


def test_public_list_is_ordered_by_category_whitelist_then_id(client: TestClient) -> None:
    promote_to_admin(client)
    for category, en in (
        ("text", "Z Text"),
        ("style", "A Style"),
        ("negative", "B Negative"),
    ):
        response = client.post(
            "/api/lexicon/tags", json={"category": category, "en": en, "zh": "合成"}
        )
        assert response.status_code == 201, response.text

    tags = client.get("/api/lexicon/tags").json()["tags"]
    assert [tag["id"] for tag in tags] == ["a_style", "b_negative", "z_text"]


def test_admin_writes_log_only_tag_id_and_action(
    client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="drawrtai")
    promote_to_admin(client)
    created = client.post(
        "/api/lexicon/tags",
        json={"category": "style", "en": "Synthetic Log Term", "zh": "合成日志词"},
    )
    assert created.status_code == 201, created.text
    tag_id = created.json()["tag"]["id"]
    patched = client.patch(f"/api/lexicon/tags/{tag_id}", json={"zh": "合成日志新词"})
    assert patched.status_code == 200
    assert client.delete(f"/api/lexicon/tags/{tag_id}").status_code == 204

    messages = [
        record.getMessage()
        for record in caplog.records
        if record.name == "drawrtai" and "lexicon tag" in record.getMessage()
    ]
    assert messages == [
        f"lexicon tag created id={tag_id}",
        f"lexicon tag updated id={tag_id}",
        f"lexicon tag deleted id={tag_id}",
    ]
    rendered = "\n".join(messages)
    assert "Synthetic Log Term" not in rendered
    assert "合成日志词" not in rendered
    assert "合成日志新词" not in rendered


def test_nickname_snapshots_survive_admin_account_deletion(client: TestClient) -> None:
    promote_to_admin(client)
    admin = client.get("/api/auth/me").json()["user"]
    tag_id = client.post(
        "/api/lexicon/tags",
        json={"category": "style", "en": "Snapshot Term", "zh": "快照"},
    ).json()["tag"]["id"]
    assert client.delete(f"/api/lexicon/tags/{tag_id}").status_code == 204

    with client.app.state.runtime.db.session_factory() as session:
        user = session.get(AppUser, admin["id"])
        assert user is not None
        session.delete(user)
        session.commit()

    with client.app.state.runtime.db.session_factory() as session:
        row = session.get(LexiconTag, tag_id)
        assert row is not None
        assert row.created_by is None
        assert row.updated_by is None
        assert row.deleted_by is None
        assert row.created_by_nickname == admin["nickname"]
        assert row.updated_by_nickname == admin["nickname"]
        assert row.deleted_by_nickname == admin["nickname"]

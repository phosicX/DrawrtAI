"""词库 seed 导入脚本（#105）：只插缺失 id、不覆盖已有行，版本只随真实写入递增。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from sqlalchemy import select

from app.core.config import Settings
from app.db.engine import Database
from app.db.models import LexiconMeta, LexiconTag
from scripts.lexicon import seed
from tests.helpers import make_client, promote_to_admin


def _write_seed(path: Path, tags: list[dict[str, object]]) -> Path:
    document = {
        "schema_version": "drawrtai.lexicon/1",
        "source": {"kind": "synthetic", "file": "synthetic.html", "categories": 19},
        "tags": tags,
    }
    path.write_text(json.dumps(document, ensure_ascii=False), encoding="utf-8")
    return path


def _tag(
    tag_id: str,
    category: str,
    en: str,
    zh: str,
    aliases_zh: list[str] | None = None,
) -> dict[str, object]:
    return {
        "id": tag_id,
        "category": category,
        "en": en,
        "zh": zh,
        "aliases_zh": aliases_zh or [],
    }


def _rows(settings: Settings) -> tuple[list[LexiconTag], int]:
    db = Database(settings)
    db.start()
    try:
        with db.session_factory() as session:
            rows = list(session.scalars(select(LexiconTag).order_by(LexiconTag.id)).all())
            meta = session.get(LexiconMeta, 1)
            return rows, int(meta.version) if meta is not None else 0
    finally:
        db.stop()


def test_seed_import_inserts_missing_rows_and_does_not_overwrite(
    settings: Settings, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    first = _write_seed(
        tmp_path / "seed1.json",
        [
            _tag(
                "synthetic_style",
                "style",
                "Synthetic Style",
                "合成风格",
                ["合成风", "风格同义"],
            ),
            _tag("low_res", "negative", "low res", "低清"),
        ],
    )

    assert seed.main(["--seed", str(first)], settings=settings) == 0
    output = capsys.readouterr().out
    assert "inserted=2" in output
    assert "skipped=0" in output
    assert "version=1" in output
    assert "Synthetic Style" not in output and "合成风格" not in output

    rows, version = _rows(settings)
    assert [row.id for row in rows] == ["low_res", "synthetic_style"]
    assert version == 1
    style = rows[1]
    assert style.category == "style"
    assert style.en == "Synthetic Style"
    assert style.zh == "合成风格"
    assert style.aliases_zh == ["合成风", "风格同义"]
    for row in rows:
        assert row.created_by is None
        assert row.created_by_nickname == "seed"
        assert row.updated_by is None
        assert row.updated_by_nickname == "seed"
        assert row.deleted_at is None

    # 管理员改过的行不能被下一次 seed 导入覆盖。
    db = Database(settings)
    db.start()
    try:
        with db.session_factory() as session:
            row = session.get(LexiconTag, "synthetic_style")
            assert row is not None
            row.zh = "管理员改过"
            row.en = "Edited In Place"
            session.commit()
    finally:
        db.stop()

    assert seed.main(["--seed", str(first)], settings=settings) == 0
    output = capsys.readouterr().out
    assert "inserted=0" in output
    assert "skipped=2" in output
    assert "version=1" in output
    rows, version = _rows(settings)
    assert version == 1
    style = next(row for row in rows if row.id == "synthetic_style")
    assert style.zh == "管理员改过"
    assert style.en == "Edited In Place"


def test_seed_import_inserts_only_missing_ids_in_a_partial_seed(
    settings: Settings, tmp_path: Path
) -> None:
    first = _write_seed(
        tmp_path / "a.json",
        [_tag("alpha", "style", "Alpha One", "甲一")],
    )
    second = _write_seed(
        tmp_path / "b.json",
        [
            _tag("alpha", "style", "Alpha Changed", "甲改"),
            _tag("beta", "artist", "Beta Two", "乙二"),
        ],
    )

    assert seed.main(["--seed", str(first)], settings=settings) == 0
    assert seed.main(["--seed", str(second)], settings=settings) == 0

    rows, version = _rows(settings)
    assert [row.id for row in rows] == ["alpha", "beta"]
    assert version == 2
    by_id = {row.id: row for row in rows}
    assert by_id["alpha"].en == "Alpha One"
    assert by_id["alpha"].zh == "甲一"
    assert by_id["beta"].en == "Beta Two"


def test_admin_edit_preserves_seed_aliases_and_cannot_replace_them(
    settings: Settings, tmp_path: Path
) -> None:
    seed_path = _write_seed(
        tmp_path / "aliases.json",
        [
            _tag(
                "synthetic_style",
                "style",
                "Synthetic Style",
                "合成风格",
                ["合成风", "风格同义"],
            )
        ],
    )
    assert seed.main(["--seed", str(seed_path)], settings=settings) == 0

    with make_client(settings) as client:
        promote_to_admin(client)
        edited = client.patch(
            "/api/lexicon/tags/synthetic_style", json={"zh": "管理员改过"}
        )
        assert edited.status_code == 200, edited.text
        assert edited.json()["tag"]["aliases_zh"] == ["合成风", "风格同义"]
        rejected = client.patch(
            "/api/lexicon/tags/synthetic_style", json={"aliases_zh": ["替换"]}
        )
        assert rejected.status_code == 400

    with make_client(settings, login=False) as client:
        tags = client.get("/api/lexicon/tags").json()["tags"]
    assert tags[0]["aliases_zh"] == ["合成风", "风格同义"]
    assert tags[0]["zh"] == "管理员改过"


def test_seed_import_loads_the_committed_seed(settings: Settings) -> None:
    assert seed.main([], settings=settings) == 0

    rows, version = _rows(settings)
    assert len(rows) == 1862
    assert {row.category for row in rows} == {
        "style",
        "artist",
        "composition",
        "camera",
        "lighting",
        "base",
        "body",
        "pose",
        "expression",
        "hair",
        "face",
        "clothing",
        "accessory",
        "environment",
        "weather",
        "props",
        "negative",
        "extra",
        "text",
    }
    assert version == 1
    assert sum(len(row.aliases_zh or []) for row in rows) == 133

    with make_client(settings, login=False) as client:
        response = client.get("/api/lexicon/tags")
        assert response.status_code == 200
        body = response.json()
        assert body["version"] == 1
        assert len(body["tags"]) == 1862


def test_seed_import_rejects_a_bad_document_without_inserting(
    settings: Settings, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    bad = _write_seed(
        tmp_path / "bad.json",
        [_tag("badcat", "not-a-category", "Bad Category", "坏分类")],
    )

    assert seed.main(["--seed", str(bad)], settings=settings) == 1
    assert "词库种子" in capsys.readouterr().err
    rows, version = _rows(settings)
    assert rows == []
    assert version == 0


def test_seed_conflict_rolls_back_the_whole_import(
    settings: Settings, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with make_client(settings) as client:
        promote_to_admin(client)
        existing = client.post(
            "/api/lexicon/tags",
            json={"category": "style", "en": "Alpha One", "zh": "已经有"},
        )
        assert existing.status_code == 201, existing.text

    conflicting = _write_seed(
        tmp_path / "conflict.json",
        [
            _tag("seed_alpha", "style", "Alpha One", "种子里的甲"),
            _tag("beta", "style", "Beta Two", "乙二"),
        ],
    )
    assert seed.main(["--seed", str(conflicting)], settings=settings) == 1
    assert "冲突" in capsys.readouterr().err
    rows, version = _rows(settings)
    assert [row.id for row in rows] == ["alpha_one"]
    assert rows[0].zh == "已经有"
    assert version == 1

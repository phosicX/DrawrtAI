"""#104 词库种子：抽取 / 清洗 / 种子与报告校验。

CI 只跑合成输入：参考 HTML（含成人向内容）和本机 `var/moderation/blocklist.txt`
都不进仓库，因此这里的夹具全部是合成词与合成 HTML。
"""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from typing import Any

import pytest

from app.services.text_gate import BUILTIN_RULES, Blocklist, TextGate
from scripts.lexicon import LexiconError, clean, extract, scan
from scripts.lexicon import build as build_cli

REPO_ROOT = Path(__file__).resolve().parents[1]
SEED_PATH = REPO_ROOT / "data" / "lexicon" / "tags.json"
REPORT_PATH = REPO_ROOT / "data" / "lexicon" / "report.json"

EXPECTED_CATEGORIES = {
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


def _html(
    categories: list[tuple[str, str, str]],
    *,
    extra_zh: str = "",
    synonyms: str = "",
) -> str:
    blocks: list[str] = []
    for cid, name, tags in categories:
        blocks.append(
            "<script>window.PG_TAGS = (window.PG_TAGS || []).concat(["
            f"{{id: '{cid}', name: '{name}', icon: 'x', tags: `\n{tags}\n`}}]);</script>"
        )
    blocks.append(f"<script>window.PG_EXTRA_ZH = `\n{extra_zh}\n`;</script>")
    blocks.append(f"<script>window.PG_ZH_SYNONYM = `\n{synonyms}\n`;</script>")
    return "<html><body>" + "".join(blocks) + "</body></html>"


def _categories(
    overrides: dict[str, list[tuple[str, str]]] | None = None,
) -> list[tuple[str, str, str]]:
    """19 个白名单分类的合成参考文件；`overrides` 替换某个分类的标签列表。"""

    overrides = overrides or {}
    result: list[tuple[str, str, str]] = []
    for cid in clean.CATEGORY_WHITELIST:
        tags = overrides.get(cid, [(f"{cid}tag", f"{cid}词")])
        text = "\n".join(f"{en}|{zh}" for en, zh in tags)
        result.append((cid, f"{cid}名称", text))
    return result


def _blocklist(tmp_path: Path, terms: list[str]) -> Path:
    path = tmp_path / "blocklist.txt"
    lines = ["# 合成词表：只用于测试，不是真实违禁词"] + [
        f"sexual\t{term}" for term in terms
    ]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _load_seed() -> dict[str, Any]:
    return json.loads(SEED_PATH.read_text(encoding="utf-8"))


def _load_report() -> dict[str, Any]:
    return json.loads(REPORT_PATH.read_text(encoding="utf-8"))


@pytest.fixture
def base_rules(tmp_path: Path) -> scan.ScanRules:
    """不命中任何合成标签的规则集；需要特定命中时再自行建词表。"""

    return scan.load_scan_rules(_blocklist(tmp_path, ["zznevermatch"]))


# ---- 抽取 ---------------------------------------------------------------------


def test_extract_parses_pg_tags_and_zh_tables_without_eval() -> None:
    html = _html(
        [
            ("style", "质量", "alpha|甲\nbeta|乙\nbadline"),
            ("negative", "负面", "gamma|丙"),
        ],
        extra_zh="甲别名|alpha\n不存在|missing",
        synonyms="乙别名|beta",
    )
    # 如果实现里 eval 了脚本，这一行会抛错；解析器只能读文本。
    html += '<script>throw new Error("must not evaluate");</script>'

    reference = extract.extract_reference(html)

    assert [category.id for category in reference.categories] == ["style", "negative"]
    style = reference.categories[0]
    assert style.name == "质量"
    assert [(tag.en, tag.zh) for tag in style.tags] == [("alpha", "甲"), ("beta", "乙")]
    assert style.malformed_lines == 1
    assert [(entry.zh, entry.en) for entry in reference.extra_zh] == [
        ("甲别名", "alpha"),
        ("不存在", "missing"),
    ]
    assert [(entry.zh, entry.en) for entry in reference.synonyms] == [("乙别名", "beta")]


def test_extract_handles_single_quoted_extra_blocks() -> None:
    html = (
        "<script>window.PG_TAGS = (window.PG_TAGS || []).concat([{\n"
        "  id: 'text', name: '文本', icon: 'x', tags: `\n"
        "long phrase|长句\n"
        "`}]);</script>\n"
        "<script>window.PG_EXTRA_ZH = ``;</script>\n"
        "<script>window.PG_ZH_SYNONYM = ``;</script>"
    )
    reference = extract.extract_reference(html)

    assert reference.categories[0].id == "text"
    assert [(tag.en, tag.zh) for tag in reference.categories[0].tags] == [
        ("long phrase", "长句")
    ]


def test_extract_rejects_duplicate_category_ids() -> None:
    html = _html([("style", "甲", "x|甲"), ("style", "乙", "y|乙")])

    with pytest.raises(extract.ReferenceFormatError):
        extract.extract_reference(html)


def test_extract_rejects_html_without_pg_tags() -> None:
    with pytest.raises(extract.ReferenceFormatError):
        extract.extract_reference("<html><script>window.PG_OTHER = 1;</script></html>")


# ---- 扫描规则（与审核共用词表）--------------------------------------------------


def test_scan_rules_match_english_by_word_boundary_and_chinese_by_substring(
    tmp_path: Path,
) -> None:
    rules = scan.load_scan_rules(_blocklist(tmp_path, ["syntheticblockedterm", "合成违禁词"]))

    assert rules.blocked("syntheticblockedterm")
    assert rules.blocked("prefix syntheticblockedterm suffix")
    assert rules.blocked("SYNTHETICBLOCKEDTERM")
    assert not rules.blocked("syntheticblockedtermx")
    assert rules.blocked("前缀合成违禁词后缀")
    assert not rules.blocked("前缀合成合规词后缀")


def test_scan_rules_include_builtin_terms(base_rules: scan.ScanRules) -> None:
    assert base_rules.blocked("nsfw")


def test_scan_rules_require_the_local_blocklist(tmp_path: Path) -> None:
    with pytest.raises(LexiconError):
        scan.load_scan_rules(tmp_path / "missing.txt")


# ---- 清洗 ---------------------------------------------------------------------


def test_clean_removes_blocked_tags_and_reports_only_counts(tmp_path: Path) -> None:
    rules = scan.load_scan_rules(_blocklist(tmp_path, ["syntheticblockedterm", "合成违禁词"]))
    reference = extract.extract_reference(
        _html(
            _categories(
                {
                    "style": [
                        ("syntheticgoodterm", "合成好词"),
                        ("syntheticblockedterm", "合成坏词"),
                        ("anothergoodterm", "前缀合成违禁词后缀"),
                    ]
                }
            )
        )
    )

    result = clean.clean_reference(reference, rules)

    tags = {(tag.category, tag.en) for tag in result.tags}
    assert ("style", "syntheticgoodterm") in tags
    assert ("style", "syntheticblockedterm") not in tags
    assert ("style", "anothergoodterm") not in tags
    assert result.categories["style"] == {
        "extracted": 3,
        "malformed": 0,
        "blocked": 2,
        "duplicate": 0,
        "kept": 1,
    }
    dumped = json.dumps(
        {"categories": result.categories, "totals": result.totals, "aliases": result.aliases},
        ensure_ascii=False,
    )
    assert "syntheticblockedterm" not in dumped
    assert "合成违禁词" not in dumped


def test_clean_dedups_case_insensitively_with_negative_priority(
    base_rules: scan.ScanRules,
) -> None:
    reference = extract.extract_reference(
        _html(
            _categories(
                {
                    "style": [("syntheticdupe", "风格义"), ("syntheticdupe", "重复义")],
                    "negative": [("SyntheticDupe", "负面义")],
                    "artist": [("syntheticdupe", "画师义")],
                }
            )
        )
    )

    result = clean.clean_reference(reference, base_rules)

    matches = [tag for tag in result.tags if tag.en.lower() == "syntheticdupe"]
    assert len(matches) == 1
    assert matches[0].category == "negative"
    assert matches[0].zh == "负面义"
    assert result.categories["style"]["duplicate"] == 2
    assert result.categories["artist"]["duplicate"] == 1
    assert result.categories["negative"]["kept"] == 1


def test_clean_slugifies_ids_and_adds_suffix_on_collision(
    base_rules: scan.ScanRules,
) -> None:
    reference = extract.extract_reference(
        _html(
            _categories(
                {
                    "style": [
                        ("Foo Bar!", "甲"),
                        ("foo-bar", "乙"),
                        ("foo_bar", "丙"),
                    ]
                }
            )
        )
    )

    result = clean.clean_reference(reference, base_rules)

    ids = {tag.en: tag.id for tag in result.tags if tag.category == "style"}
    assert ids["Foo Bar!"] == "foo_bar"
    assert ids["foo-bar"] == "foo_bar_2"
    assert ids["foo_bar"] == "foo_bar_3"
    assert clean.slugify("Hello, World!") == "hello_world"
    assert clean.slugify("---") == "tag"


def test_clean_attaches_aliases_by_en_and_drops_unmatched(tmp_path: Path) -> None:
    rules = scan.load_scan_rules(_blocklist(tmp_path, ["zznevermatch", "合成违禁词"]))
    reference = extract.extract_reference(
        _html(
            _categories(
                {
                    "style": [
                        ("syntheticalpha", "甲"),
                        ("syntheticbeta", "乙"),
                    ]
                }
            ),
            extra_zh=(
                "甲别名|syntheticalpha\n"
                "乙别名|SyntheticBeta\n"
                "不存在|syntheticmissing\n"
                "甲|syntheticalpha\n"
                "甲别名|syntheticalpha\n"
                "合成违禁词|syntheticalpha"
            ),
            synonyms="阿尔法|syntheticalpha",
        )
    )

    result = clean.clean_reference(reference, rules)

    by_en = {tag.en: tag for tag in result.tags}
    assert by_en["syntheticalpha"].aliases_zh == ["甲别名", "阿尔法"]
    assert by_en["syntheticbeta"].aliases_zh == ["乙别名"]
    aliases = result.aliases
    assert aliases["extra_zh"] == 6
    assert aliases["synonyms"] == 1
    assert aliases["unmatched"] == 1
    assert aliases["blocked"] == 1
    assert aliases["duplicate"] == 2
    assert aliases["attached"] == 3
    assert all(tag.en not in {"甲别名", "阿尔法"} for tag in result.tags)


def test_clean_rejects_unknown_or_missing_whitelist_categories(
    base_rules: scan.ScanRules,
) -> None:
    with_unknown = [*_categories(), ("unknown", "未知", "x|甲")]
    with pytest.raises(clean.LexiconError):
        clean.clean_reference(extract.extract_reference(_html(with_unknown)), base_rules)

    without_text = [item for item in _categories() if item[0] != "text"]
    with pytest.raises(clean.LexiconError):
        clean.clean_reference(extract.extract_reference(_html(without_text)), base_rules)


# ---- CLI ----------------------------------------------------------------------


def test_cli_builds_seed_and_report_from_synthetic_inputs(tmp_path: Path) -> None:
    html = _html(
        _categories(
            {
                "style": [
                    ("syntheticgoodterm", "合成好词"),
                    ("syntheticblockedterm", "合成坏词"),
                ]
            }
        )
    )
    html_path = tmp_path / "ref.html"
    html_path.write_text(html, encoding="utf-8")
    blocklist = _blocklist(tmp_path, ["syntheticblockedterm"])
    out = tmp_path / "tags.json"
    report = tmp_path / "report.json"
    argv = [
        "--html",
        str(html_path),
        "--blocklist",
        str(blocklist),
        "--out",
        str(out),
        "--report",
        str(report),
        "--source",
        "synthetic.html",
    ]

    assert build_cli.main(argv) == 0

    seed = json.loads(out.read_text(encoding="utf-8"))
    counts = json.loads(report.read_text(encoding="utf-8"))
    assert seed["schema_version"] == clean.SCHEMA_VERSION
    assert seed["source"]["file"] == "synthetic.html"
    assert seed["source"]["categories"] == 19
    assert len(seed["tags"]) == counts["totals"]["kept"]
    assert "syntheticblockedterm" not in out.read_text(encoding="utf-8")
    assert "syntheticblockedterm" not in report.read_text(encoding="utf-8")

    first = out.read_text(encoding="utf-8")
    assert build_cli.main(argv) == 0
    assert out.read_text(encoding="utf-8") == first, "脚本必须可重跑且输出稳定"


def test_cli_refuses_missing_blocklist(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    html_path = tmp_path / "ref.html"
    html_path.write_text(_html(_categories()), encoding="utf-8")
    out = tmp_path / "tags.json"

    code = build_cli.main(
        [
            "--html",
            str(html_path),
            "--blocklist",
            str(tmp_path / "missing.txt"),
            "--out",
            str(out),
            "--report",
            str(tmp_path / "report.json"),
        ]
    )

    assert code == 1
    assert not out.exists()
    assert "违禁词表" in capsys.readouterr().err


# ---- 种子与报告（CI 守产物）-----------------------------------------------------


def test_seed_matches_schema() -> None:
    seed = _load_seed()

    assert set(seed) == {"schema_version", "source", "tags"}
    assert seed["schema_version"] == clean.SCHEMA_VERSION
    assert seed["source"]["kind"] == "reference-html"
    assert seed["source"]["file"] == "tmp/提示词生成器.html"
    assert seed["source"]["categories"] == 19
    assert isinstance(seed["tags"], list) and seed["tags"]
    for tag in seed["tags"]:
        assert set(tag) == {"id", "category", "en", "zh", "aliases_zh"}
        assert isinstance(tag["id"], str) and tag["id"]
        assert isinstance(tag["category"], str) and tag["category"]
        assert isinstance(tag["en"], str) and tag["en"]
        assert isinstance(tag["zh"], str) and tag["zh"]
        assert isinstance(tag["aliases_zh"], list)
        assert all(isinstance(alias, str) and alias for alias in tag["aliases_zh"])


def test_seed_uses_only_the_nineteen_whitelist_categories() -> None:
    seed = _load_seed()
    categories = {tag["category"] for tag in seed["tags"]}

    assert categories == EXPECTED_CATEGORIES
    assert set(clean.CATEGORY_WHITELIST) == EXPECTED_CATEGORIES
    assert len(clean.CATEGORY_WHITELIST) == 19


def test_seed_ids_and_en_are_unique() -> None:
    seed = _load_seed()
    tags = seed["tags"]

    ids = [tag["id"] for tag in tags]
    assert len(ids) == len(set(ids))
    assert all(clean.slugify(tag_id) == tag_id for tag_id in ids)
    ens = [tag["en"].lower() for tag in tags]
    assert len(ens) == len(set(ens))
    for tag in tags:
        base = clean.slugify(tag["en"])
        assert tag["id"] == base or tag["id"].startswith(base + "_")


@pytest.mark.parametrize("field", ["en", "zh", "aliases_zh"])
def test_seed_has_no_builtin_blocked_terms(field: str) -> None:
    seed = _load_seed()
    gate = TextGate(
        builtin=BUILTIN_RULES,
        external=Blocklist(path=Path("unused"), rules=(), loaded=False),
    )

    for tag in seed["tags"]:
        value = tag[field]
        values = value if isinstance(value, list) else [value]
        for text in values:
            assert not gate.review(text).blocked, tag["id"]


def test_report_matches_seed_and_contains_only_counts() -> None:
    seed = _load_seed()
    report = _load_report()

    assert report["schema_version"] == clean.SCHEMA_VERSION
    assert set(report) == {
        "schema_version",
        "categories",
        "totals",
        "aliases",
    }
    assert set(report["categories"]) == EXPECTED_CATEGORIES
    assert report["totals"]["kept"] == len(seed["tags"])
    assert sum(counts["kept"] for counts in report["categories"].values()) == len(
        seed["tags"]
    )
    seed_counts = Counter(tag["category"] for tag in seed["tags"])
    for category, counts in report["categories"].items():
        assert set(counts) == {"extracted", "malformed", "blocked", "duplicate", "kept"}
        assert all(isinstance(value, int) for value in counts.values())
        assert counts["extracted"] == counts["blocked"] + counts["duplicate"] + counts["kept"]
        assert counts["kept"] == seed_counts.get(category, 0)
    assert all(isinstance(value, int) for value in report["aliases"].values())

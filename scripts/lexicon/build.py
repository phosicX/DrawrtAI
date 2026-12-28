"""抽取并清洗词库种子（#104）。

用法（在仓库根）：

    .\\.venv\\Scripts\\python.exe scripts\\lexicon\\build.py

默认输入：
- 参考 HTML：`tmp/提示词生成器.html`（本机、gitignored、不进仓库）
- 违禁词表：`var/moderation/blocklist.txt`（与审核共用、本机、不进仓库）

默认产物：
- `data/lexicon/tags.json`（`schema_version` + `source` + 词条）
- `data/lexicon/report.json`（只含每类保留/剔除计数，不含任何词条原文）
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.lexicon import LexiconError  # noqa: E402
from scripts.lexicon.clean import (  # noqa: E402
    build_report,
    build_seed,
    clean_reference,
)
from scripts.lexicon.extract import extract_reference  # noqa: E402
from scripts.lexicon.scan import load_scan_rules  # noqa: E402

DEFAULT_HTML = REPO_ROOT / "tmp" / "提示词生成器.html"
DEFAULT_BLOCKLIST = REPO_ROOT / "var" / "moderation" / "blocklist.txt"
DEFAULT_OUTPUT = REPO_ROOT / "data" / "lexicon" / "tags.json"
DEFAULT_REPORT = REPO_ROOT / "data" / "lexicon" / "report.json"


def _display_path(path: Path) -> str:
    try:
        return path.resolve().relative_to(REPO_ROOT).as_posix()
    except ValueError:
        return path.as_posix()


def _write_json(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )


def build(
    html_path: Path,
    blocklist_path: Path,
    *,
    source_label: str | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """读取参考 HTML 与本地词表，返回 `(种子, 报告)`。"""

    html = html_path.read_text(encoding="utf-8")
    reference = extract_reference(html)
    rules = load_scan_rules(blocklist_path)
    result = clean_reference(reference, rules)
    seed = build_seed(result, source_file=source_label or _display_path(html_path))
    report = build_report(result)
    return seed, report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Extract and clean the lexicon seed from the local reference HTML"
    )
    parser.add_argument("--html", type=Path, default=DEFAULT_HTML, help="参考 HTML 路径")
    parser.add_argument(
        "--blocklist",
        type=Path,
        default=DEFAULT_BLOCKLIST,
        help="本机违禁词表（默认 var/moderation/blocklist.txt，不进仓库）",
    )
    parser.add_argument("--out", type=Path, default=DEFAULT_OUTPUT, help="种子 JSON 输出路径")
    parser.add_argument(
        "--report", type=Path, default=DEFAULT_REPORT, help="计数报告输出路径"
    )
    parser.add_argument(
        "--source",
        default=None,
        help="写入 source.file 的来源标签；默认按 --html 路径",
    )
    args = parser.parse_args(argv)

    try:
        seed, report = build(args.html, args.blocklist, source_label=args.source)
    except (LexiconError, OSError, UnicodeDecodeError) as exc:
        print(f"lexicon: {exc}", file=sys.stderr)
        return 1
    _write_json(args.out, seed)
    _write_json(args.report, report)

    totals = report["totals"]
    aliases = report["aliases"]
    print(
        "词库种子已生成："
        f"kept={totals['kept']} blocked={totals['blocked']} "
        f"duplicate={totals['duplicate']} aliases={aliases['attached']}"
    )
    print(f"  {args.out}")
    print(f"  {args.report}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
